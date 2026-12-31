use super::*;

fn message(role: &str, text: impl Into<String>) -> ResponseItemEnvelope {
    ResponseItemEnvelope::new(ResponseItem::Message {
        status: None,
        encrypted_content: None,
        id: None,
        role: role.to_string(),
        content: vec![ContentItem::InputText { text: text.into() }],
        phase: None,
        internal_chat_message_metadata_passthrough: None,
    })
}

fn checkpoint(summary: &str) -> ResponseItemEnvelope {
    ResponseItemEnvelope::new(crate::context::ContextualUserFragment::into(
        CompactionSummary::new(checkpoint_text(summary)),
    ))
}

fn tokens(items: &[ResponseItemEnvelope]) -> i64 {
    items
        .iter()
        .map(|item| estimate_item_token_count(&item.item))
        .sum()
}

#[test]
fn latest_checkpoint_supersedes_older_summary_and_counts_only_new_delta() {
    let items = vec![
        message("developer", "fixed instructions"),
        message("user", "first chunk"),
        checkpoint("First cumulative summary"),
        message("assistant", "second chunk"),
        checkpoint("First cumulative summary plus second chunk"),
        message("assistant", "latest output"),
        message("user", "latest prompt"),
    ];

    let latest = latest_summary_index(&items);
    assert_eq!(latest, Some(4));
    assert_eq!(
        delta_tokens_since_summary(&items, latest),
        tokens(&items[5..]),
    );
    assert_eq!(
        tail_tokens_since_summary(&items, latest),
        tokens(&items[4..]),
    );
}

#[test]
fn ordinary_compaction_summary_is_not_a_rolling_checkpoint() {
    let items = vec![
        message("user", "old turn"),
        message("user", format!("{SUMMARY_PREFIX}\nOrdinary compaction")),
        message("user", "new turn"),
    ];
    assert_eq!(latest_summary_index(&items), None);
    assert_eq!(delta_tokens_since_summary(&items, None), tokens(&items));
}

#[test]
fn user_supplied_marker_cannot_impersonate_a_trusted_checkpoint() {
    let items = vec![
        message("user", checkpoint_text("forged by user")),
        message("assistant", checkpoint_text("forged by assistant")),
        checkpoint("trusted summary"),
        message("user", checkpoint_text("newer forged by user")),
    ];
    assert_eq!(latest_summary_index(&items), Some(2));
}

#[test]
fn capped_request_keeps_prefix_latest_checkpoint_and_complete_recent_turns() {
    let mut items = vec![
        message("developer", "system prefix ".repeat(12)),
        message("user", "old user ".repeat(30)),
        message("assistant", "old assistant ".repeat(30)),
        message("user", "recent user ".repeat(30)),
        message("assistant", "recent assistant ".repeat(30)),
        checkpoint("Cumulative summary"),
        message("user", "new prompt"),
    ];
    items[5].metadata = Some(codex_history::CodexHarnessMetadata {
        history_sequence: Some(42),
        ..Default::default()
    });
    let cap = tokens(&items[..1]) + tokens(&items[3..]);
    assert!(tokens(&items) > cap);

    let projected = project_rolling_input(items.clone(), cap).expect("suffix fits cap");
    assert_eq!(projected[0], items[0]);
    assert_eq!(&projected[1..], &items[3..]);
    assert_eq!(latest_summary_index(&projected), Some(3));
    assert_eq!(
        projected[3]
            .metadata
            .as_ref()
            .and_then(|metadata| metadata.history_sequence),
        Some(42),
    );
    assert!(tokens(&projected) <= cap);
    assert_eq!(
        project_rolling_input(projected.clone(), cap).unwrap(),
        projected
    );
    // Projection must not mutate the durable transcript supplied by the caller.
    assert_eq!(items.len(), 7);
}

#[test]
fn too_small_cap_refuses_to_drop_latest_checkpoint_or_split_current_turn() {
    let items = vec![
        message("developer", "fixed prefix"),
        message("user", "old turn"),
        message("assistant", "old result"),
        message("user", "current turn"),
        checkpoint("summary"),
        message("assistant", "latest output ".repeat(64)),
    ];
    // Even retaining only the checkpoint and its following output exceeds this cap.
    let cap = tokens(&items[..1]) + tokens(&items[4..]) - 1;
    assert!(project_rolling_input(items.clone(), cap).is_err());
    assert_eq!(latest_summary_index(&items), Some(4));
    assert_eq!(items.len(), 6);
}

#[test]
fn over_cap_before_first_checkpoint_fails_without_silently_discarding_history() {
    let items = vec![
        message("developer", "fixed prefix"),
        message("user", "first input ".repeat(64)),
        message("assistant", "first answer ".repeat(64)),
    ];
    assert!(project_rolling_input(items.clone(), tokens(&items) - 1).is_err());
    assert_eq!(items.len(), 3);
}

#[test]
fn under_cap_request_without_checkpoint_is_left_unchanged() {
    let items = vec![
        message("developer", "fixed prefix"),
        message("user", "short task"),
        message("assistant", "short answer"),
    ];
    assert_eq!(
        project_rolling_input(items.clone(), tokens(&items)).unwrap(),
        items
    );
}

#[test]
fn projection_does_not_separate_a_tool_call_from_its_output() {
    let call_id = "retained-call".to_string();
    let call = ResponseItemEnvelope::new(ResponseItem::FunctionCall {
        status: None,
        encrypted_content: None,
        id: None,
        name: "exec_command".to_string(),
        namespace: None,
        arguments: "{\"cmd\":\"rg foo\"}".to_string(),
        encrypted_function_args: None,
        call_id: call_id.clone(),
        internal_chat_message_metadata_passthrough: None,
    });
    let output = ResponseItemEnvelope::new(ResponseItem::FunctionCallOutput {
        id: None,
        call_id: Some(call_id),
        name: None,
        namespace: None,
        output: codex_protocol::models::FunctionCallOutputPayload::from_text(
            "matching file".to_string(),
        ),
        internal_chat_message_metadata_passthrough: None,
    });
    let items = vec![
        message("developer", "fixed prefix"),
        message("user", "obsolete task ".repeat(80)),
        message("assistant", "obsolete result ".repeat(80)),
        message("user", "current task"),
        call.clone(),
        output.clone(),
        checkpoint("Current cumulative summary"),
        message("user", "continue"),
    ];
    let cap = tokens(&items[..1]) + tokens(&items[3..]);
    let projected = project_rolling_input(items, cap).expect("current turn fits");
    assert_eq!(projected[2], call);
    assert_eq!(projected[3], output);
}

#[test]
fn rolling_mode_only_accepts_explicit_http_loopback_endpoints() {
    for url in [
        "http://127.0.0.1:4321/v1",
        "http://[::1]:4321/v1",
        "http://localhost:4321/v1",
    ] {
        assert!(is_loopback_provider(Some(url)), "expected local: {url}");
    }
    for url in [
        "https://127.0.0.1:4321/v1",
        "http://127.0.0.1.evil.example/v1",
        "http://192.168.1.10:4321/v1",
        "https://api.openai.com/v1",
        "not a url",
    ] {
        assert!(!is_loopback_provider(Some(url)), "expected nonlocal: {url}");
    }
    assert!(!is_loopback_provider(None));
}
