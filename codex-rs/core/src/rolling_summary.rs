//! Opt-in SCF rolling checkpoints. The durable transcript remains append-only; only
//! the model request is projected when it reaches the configured session cap.

use crate::compact::SUMMARY_PREFIX;
use crate::context::CompactionSummary;
use crate::context_manager::estimate_item_token_count;
use crate::context_manager::is_user_turn_boundary;
use codex_history::ResponseItemEnvelope;
use codex_protocol::error::CodexErr;
use codex_protocol::error::Result as CodexResult;
use codex_protocol::models::ContentItem;
use codex_protocol::models::ContentItemProvenance;
use codex_protocol::models::ResponseItem;

pub(crate) const ROLLING_MARKER: &str = "[SCF rolling checkpoint]";

pub(crate) fn checkpoint_text(summary: &str) -> String {
    format!("{SUMMARY_PREFIX}\n{ROLLING_MARKER}\n{summary}")
}

pub(crate) fn latest_summary_index(items: &[ResponseItemEnvelope]) -> Option<usize> {
    items.iter().rposition(|envelope| {
        let ResponseItem::Message {
            role,
            content,
            internal_chat_message_metadata_passthrough: Some(metadata),
            ..
        } = &envelope.item
        else {
            return false;
        };
        if role != "user" {
            return false;
        }
        content.iter().enumerate().any(|(index, part)| {
            matches!(part, ContentItem::InputText { text }
                if text.starts_with(&format!("{SUMMARY_PREFIX}\n{ROLLING_MARKER}\n")))
                && metadata
                    .content_item_kinds
                    .as_ref()
                    .and_then(|kinds| kinds.get(index))
                    .is_some_and(|kind| kind.0 == CompactionSummary::KIND)
                && metadata
                    .content_item_metadata
                    .as_ref()
                    .and_then(|sources| sources.get(index))
                    .is_some_and(|source| {
                        matches!(
                            &source.provenance,
                            ContentItemProvenance::Harness { hook: false }
                        )
                    })
        })
    })
}

pub(crate) fn delta_tokens_since_summary(
    items: &[ResponseItemEnvelope],
    summary_index: Option<usize>,
) -> i64 {
    let start = summary_index.map_or_else(
        || {
            items
                .iter()
                .position(|item| is_user_turn_boundary(&item.item))
                .unwrap_or(items.len())
        },
        |index| index.saturating_add(1),
    );
    items[start..]
        .iter()
        .map(|item| estimate_item_token_count(&item.item))
        .fold(0_i64, i64::saturating_add)
}

pub(crate) fn tail_tokens_since_summary(
    items: &[ResponseItemEnvelope],
    summary_index: Option<usize>,
) -> i64 {
    let summary_tokens = summary_index
        .and_then(|index| items.get(index))
        .map(|item| estimate_item_token_count(&item.item))
        .unwrap_or(0);
    summary_tokens.saturating_add(delta_tokens_since_summary(items, summary_index))
}

/// A cap on model-visible *request* items, not on the saved session transcript.
/// Remove complete old turns rather than splitting a tool call from its output.
pub(crate) fn project_rolling_input(
    items: Vec<ResponseItemEnvelope>,
    request_cap_tokens: i64,
) -> CodexResult<Vec<ResponseItemEnvelope>> {
    if request_cap_tokens <= 0 {
        return Err(CodexErr::InvalidRequest(
            "SCF rolling request cap must be positive".to_string(),
        ));
    }
    let tokens = items
        .iter()
        .map(|item| estimate_item_token_count(&item.item))
        .collect::<Vec<_>>();
    let total = tokens.iter().copied().fold(0_i64, i64::saturating_add);
    if total <= request_cap_tokens {
        return Ok(items);
    }
    let Some(first_turn) = items
        .iter()
        .position(|item| is_user_turn_boundary(&item.item))
    else {
        return Err(CodexErr::InvalidRequest(
            "SCF rolling request prefix alone exceeded its cap".to_string(),
        ));
    };

    let Some(latest_summary) = latest_summary_index(&items) else {
        return Err(CodexErr::InvalidRequest(
            "SCF rolling request exceeded its cap before the first checkpoint".to_string(),
        ));
    };
    let prefix_tokens = tokens[..first_turn]
        .iter()
        .copied()
        .fold(0_i64, i64::saturating_add);
    let mut remaining_tokens = total.saturating_sub(prefix_tokens);
    let mut cut = None;
    for index in first_turn..=latest_summary {
        if index > first_turn {
            remaining_tokens = remaining_tokens.saturating_sub(tokens[index - 1]);
        }
        if is_user_turn_boundary(&items[index].item)
            && prefix_tokens.saturating_add(remaining_tokens) <= request_cap_tokens
        {
            cut = Some(index);
            break;
        }
    }
    let Some(cut) = cut else {
        return Err(CodexErr::InvalidRequest(
            "SCF rolling request cannot fit its cap without losing the latest checkpoint or splitting a turn".to_string(),
        ));
    };
    let mut projected = Vec::with_capacity(first_turn + items.len() - cut);
    projected.extend(items[..first_turn].iter().cloned());
    projected.extend(items[cut..].iter().cloned());
    Ok(projected)
}

pub(crate) fn is_loopback_provider(base_url: Option<&str>) -> bool {
    let Some(url) = base_url.and_then(|base| url::Url::parse(base).ok()) else {
        return false;
    };
    if url.scheme() != "http" {
        return false;
    }
    match url.host() {
        Some(url::Host::Ipv4(address)) => address.is_loopback(),
        Some(url::Host::Ipv6(address)) => address.is_loopback(),
        Some(url::Host::Domain(domain)) => domain.eq_ignore_ascii_case("localhost"),
        None => false,
    }
}

#[cfg(test)]
#[path = "rolling_summary_tests.rs"]
mod tests;
