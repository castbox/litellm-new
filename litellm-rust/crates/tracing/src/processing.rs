use std::borrow::Cow;

use fancy_regex::Result;
use percent_encoding::percent_decode_str;

use crate::{REDACTED, SecretRedactor};

const REDACTION_WINDOW_MARGIN: usize = 8192;

#[derive(Clone, Copy, Debug)]
pub struct Policy {
    pub redact: bool,
    pub base64_limit: i64,
    pub text_limit: i64,
}

#[derive(Clone, Debug)]
pub struct DiagnosticInput {
    pub message: String,
    pub exception: Option<String>,
    pub stack: Option<String>,
    pub leaves: Vec<(Option<String>, String)>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DiagnosticOutput {
    pub message: String,
    pub exception: Option<String>,
    pub stack: Option<String>,
    pub leaves: Vec<String>,
    pub changed: bool,
}

pub struct Processor {
    redactor: SecretRedactor,
}

impl Processor {
    pub fn new(minimum_custom_key_length: usize) -> Self {
        Self {
            redactor: SecretRedactor::new(minimum_custom_key_length),
        }
    }

    pub fn redact_text(&self, text: &str) -> Result<String> {
        self.redactor.try_redact(text)
    }

    pub fn redact_structured_text(&self, key: Option<&str>, text: &str) -> Result<String> {
        self.redactor.try_redact_structured(key, text)
    }

    pub fn redact_client_message(&self, text: &str) -> Result<String> {
        self.redactor.try_redact_internal(text)
    }

    pub fn process_diagnostic(
        &self,
        input: &DiagnosticInput,
        policy: Policy,
    ) -> Result<DiagnosticOutput> {
        let leaf_slices = input
            .leaves
            .iter()
            .map(|(key, text)| (key.as_deref(), text.as_str()))
            .collect::<Vec<_>>();
        self.process_diagnostic_borrowed(
            &input.message,
            input.exception.as_deref(),
            input.stack.as_deref(),
            &leaf_slices,
            policy,
        )
    }

    pub fn process_diagnostic_borrowed(
        &self,
        message_in: &str,
        exception_in: Option<&str>,
        stack_in: Option<&str>,
        leaves_in: &[(Option<&str>, &str)],
        policy: Policy,
    ) -> Result<DiagnosticOutput> {
        let message = self.process_text(message_in, policy)?;
        let exception = exception_in
            .map(|text| self.process_text(text, policy))
            .transpose()?;
        let stack = stack_in
            .map(|text| self.process_text(text, policy))
            .transpose()?;
        let leaves = leaves_in
            .iter()
            .map(|(key, text)| self.process_leaf(*key, text, policy))
            .collect::<Result<Vec<_>>>()?;
        let changed = message != message_in
            || exception.as_deref() != exception_in
            || stack.as_deref() != stack_in
            || leaves
                .iter()
                .zip(leaves_in)
                .any(|(processed, (_, original))| processed != original);
        Ok(DiagnosticOutput {
            message,
            exception,
            stack,
            leaves,
            changed,
        })
    }

    pub fn scrub_access_arguments(&self, arguments: &[String]) -> Result<Vec<String>> {
        arguments
            .iter()
            .map(|argument| self.scrub_access_arg(argument))
            .collect()
    }

    fn process_text(&self, text: &str, policy: Policy) -> Result<String> {
        let collapsed = if policy.base64_limit > 0 {
            collapse_base64(text, policy.base64_limit as usize)
        } else {
            Cow::Borrowed(text)
        };
        if policy.redact && policy.text_limit > 0 {
            let text_limit = policy.text_limit as usize;
            if collapsed.len() > text_limit {
                let length = char_count(&collapsed);
                if length > text_limit {
                    return self.redact_and_truncate(&collapsed, length, text_limit);
                }
            }
        }
        let redacted = if policy.redact {
            self.redact_text(&collapsed)?
        } else {
            collapsed.into_owned()
        };
        Ok(
            if policy.text_limit > 0
                && redacted.len() > policy.text_limit as usize
                && char_count(&redacted) > policy.text_limit as usize
            {
                truncate_text(&redacted, policy.text_limit as usize)
            } else {
                redacted
            },
        )
    }

    fn process_leaf(&self, key: Option<&str>, text: &str, policy: Policy) -> Result<String> {
        if !policy.redact {
            return Ok(text.to_owned());
        }
        let collapsed = if policy.base64_limit > 0 {
            collapse_base64(text, policy.base64_limit as usize)
        } else {
            Cow::Borrowed(text)
        };
        if policy.text_limit > 0 {
            let text_limit = policy.text_limit as usize;
            if collapsed.len() > text_limit {
                let length = char_count(&collapsed);
                if length > text_limit {
                    if self.redactor.is_sensitive_key(key) {
                        return Ok(REDACTED.to_owned());
                    }
                    return self.redact_and_truncate(&collapsed, length, text_limit);
                }
            }
        }
        self.redact_structured_text(key, &collapsed)
    }

    fn redact_and_truncate(&self, text: &str, length: usize, text_limit: usize) -> Result<String> {
        if length <= text_limit.saturating_add(2 * REDACTION_WINDOW_MARGIN) {
            let redacted = self.redact_text(text)?;
            return Ok(if char_count(&redacted) > text_limit {
                truncate_text(&redacted, text_limit)
            } else {
                redacted
            });
        }

        let kept = text_limit.saturating_sub(marker(length).len());
        if kept == 0 {
            let head_window =
                &text[..char_offset(text, text_limit.saturating_add(REDACTION_WINDOW_MARGIN))];
            let redacted_head = self.redact_text(head_window)?;
            let head_margin = &head_window[char_offset(head_window, text_limit)..];
            if has_unclosed_block_marker(&redacted_head) || !has_safe_delimiter(head_margin) {
                return Ok(REDACTED[..REDACTED.len().min(text_limit)].to_owned());
            }
            return Ok(redacted_head[..char_offset(&redacted_head, text_limit)].to_owned());
        }

        let head = kept / 2;
        let tail = kept - head;
        let head_window = &text[..char_offset(text, head.saturating_add(REDACTION_WINDOW_MARGIN))];
        let tail_window =
            &text[char_offset_from_end(text, tail.saturating_add(REDACTION_WINDOW_MARGIN))..];
        let redacted_head = self.redact_text(head_window)?;
        let redacted_tail = self.redact_text(tail_window)?;

        let head_margin = &head_window[char_offset(head_window, head)..];
        let tail_margin = &tail_window[..char_offset(tail_window, REDACTION_WINDOW_MARGIN)];
        let head_unclosed = has_unclosed_block_marker(&redacted_head);
        let head_unsafe = head_unclosed || !has_safe_delimiter(head_margin);
        let tail_unsafe =
            head_unclosed || has_unclosed_block_marker(&redacted_tail) || !has_safe_delimiter(tail_margin);

        let kept_head = if head_unsafe {
            &REDACTED[..REDACTED.len().min(head)]
        } else {
            &redacted_head[..char_offset(&redacted_head, head)]
        };
        let kept_tail = if tail_unsafe {
            &REDACTED[..REDACTED.len().min(tail)]
        } else {
            &redacted_tail[char_offset_from_end(&redacted_tail, tail)..]
        };
        let skipped = length.saturating_sub(char_count(kept_head) + char_count(kept_tail));
        Ok(format!("{kept_head}{}{kept_tail}", marker(skipped)))
    }

    fn scrub_access_arg(&self, value: &str) -> Result<String> {
        let length = value.chars().count();
        let scanned = if length <= 512 {
            value
        } else {
            let head = &value[..char_offset(value, 512)];
            if head.contains('?') {
                &head[..head.rfind(['?', '&']).unwrap_or(0)]
            } else {
                head
            }
        };
        let scrubbed = self.redact_text(scanned)?;
        let (path, query) = scrubbed
            .split_once('?')
            .map_or((scrubbed.as_str(), None), |(path, query)| {
                (path, Some(query))
            });
        let safe = if self.hides_encoded_credential(path)? {
            REDACTED.to_owned()
        } else if query.is_some() && self.hides_encoded_credential(&scrubbed)? {
            format!("{path}?{REDACTED}")
        } else {
            scrubbed
        };
        Ok(if length > 512 {
            format!(
                "{safe}... ({} more chars truncated) ...",
                length - scanned.chars().count()
            )
        } else {
            safe
        })
    }

    fn hides_encoded_credential(&self, value: &str) -> Result<bool> {
        if !value.as_bytes().contains(&b'%') {
            return Ok(false);
        }
        let decoded = percent_decode_str(value).decode_utf8_lossy();
        Ok(self.redact_text(&decoded)? != decoded)
    }
}

fn has_unclosed_block_marker(text: &str) -> bool {
    let lowered = text.to_ascii_lowercase();
    lowered.contains("private key-----")
        || (lowered.contains("\"service_account\"") && lowered.contains("\"type\""))
}

fn has_safe_delimiter(text: &str) -> bool {
    text.bytes().any(|byte| {
        matches!(
            byte,
            b' ' | b'\t' | b'\r' | b'\n' | b'\'' | b'"' | b',' | b'}' | b')' | b']' | b'>' | b'&'
        )
    })
}

fn char_count(text: &str) -> usize {
    if text.is_ascii() {
        text.len()
    } else {
        text.chars().count()
    }
}

fn char_offset(text: &str, count: usize) -> usize {
    if text.is_ascii() {
        return count.min(text.len());
    }
    text.char_indices()
        .nth(count)
        .map_or(text.len(), |(index, _)| index)
}

fn char_offset_from_end(text: &str, tail_count: usize) -> usize {
    if tail_count == 0 {
        return text.len();
    }
    if text.is_ascii() {
        return text.len().saturating_sub(tail_count);
    }
    text.char_indices()
        .rev()
        .nth(tail_count - 1)
        .map_or(0, |(index, _)| index)
}

fn marker(skipped_chars: usize) -> String {
    format!(
        "... (litellm_truncated skipped {skipped_chars} chars. Truncation is a stdout logging safeguard. Full, untruncated data is logged to logging callbacks (OTEL, Datadog, etc.) and at DEBUG level. To increase the truncation limit, set `MAX_STRING_LENGTH_STDOUT_LOG` in your env.) ..."
    )
}

fn truncate_text(text: &str, limit: usize) -> String {
    let length = text.chars().count();
    let kept = limit.saturating_sub(marker(length).len());
    if kept == 0 {
        return text[..char_offset(text, limit)].to_owned();
    }
    let head = kept / 2;
    let tail = kept - head;
    format!(
        "{}{}{}",
        &text[..char_offset(text, head)],
        marker(length - kept),
        &text[char_offset(text, length - tail)..]
    )
}

fn base64_byte(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || byte == b'+' || byte == b'/'
}

fn looks_like_base64(run: &str) -> bool {
    let unpadded = run.trim_end_matches('=');
    let lower_hex = unpadded
        .bytes()
        .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte));
    let upper_hex = unpadded
        .bytes()
        .all(|byte| byte.is_ascii_digit() || (b'A'..=b'F').contains(&byte));
    let repeated = unpadded.bytes().all(|byte| byte == unpadded.as_bytes()[0]);
    (!lower_hex && !upper_hex) || repeated
}

fn base64_size(chars: usize) -> String {
    let bytes = chars as f64 * 3.0 / 4.0;
    if bytes >= 1024.0 * 1024.0 {
        return format!("{:.2}MB", bytes / (1024.0 * 1024.0));
    }
    if bytes >= 1024.0 {
        return format!("{:.1}KB", bytes / 1024.0);
    }
    format!("{}B", bytes as usize)
}

fn has_possible_base64_run(bytes: &[u8], min_chars: usize) -> bool {
    if bytes.len() < min_chars {
        return false;
    }
    let step = (min_chars / 2).max(1);
    let mut index = 0;
    while index + step <= bytes.len() {
        if bytes[index..index + step]
            .iter()
            .all(|&byte| base64_byte(byte))
        {
            return true;
        }
        index += step;
    }
    false
}

fn collapse_base64(text: &str, limit: usize) -> Cow<'_, str> {
    let bytes = text.as_bytes();
    if !has_possible_base64_run(bytes, limit + 1) {
        return Cow::Borrowed(text);
    }
    let mut position = 0;
    let mut previous = 0;
    let mut output = String::new();
    while position < bytes.len() {
        if !base64_byte(bytes[position]) || (position > 0 && base64_byte(bytes[position - 1])) {
            position += 1;
            continue;
        }
        let start = position;
        while position < bytes.len() && base64_byte(bytes[position]) {
            position += 1;
        }
        let run_end = position;
        while position < bytes.len() && position - run_end < 2 && bytes[position] == b'=' {
            position += 1;
        }
        let run = &text[start..position];
        if run_end - start > limit && looks_like_base64(run) {
            output.push_str(&text[previous..start]);
            output.push_str(&format!(
                "[base64_data truncated: {}]",
                base64_size(run.len())
            ));
            previous = position;
        }
    }
    if previous == 0 {
        return Cow::Borrowed(text);
    }
    output.push_str(&text[previous..]);
    Cow::Owned(output)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn redaction_precedes_the_text_bound_and_preserves_unicode_character_limits() {
        let processor = Processor::new(16);
        let secret = format!("sk-{}", "q".repeat(48));
        let text = format!("{}{}{}", "é".repeat(110), secret, "界".repeat(1000));
        let input = DiagnosticInput {
            message: text,
            exception: None,
            stack: None,
            leaves: vec![],
        };
        let output = processor
            .process_diagnostic(
                &input,
                Policy {
                    redact: true,
                    base64_limit: 0,
                    text_limit: 500,
                },
            )
            .unwrap();
        assert!(output.message.chars().count() <= 500);
        assert!(!output.message.contains("sk-qq"));
        assert!(output.changed);
    }

    #[test]
    fn base64_collapse_applies_to_debug_and_exceptions_without_touching_hex() {
        let processor = Processor::new(16);
        let input = DiagnosticInput {
            message: format!("image={} digest={}", "Q".repeat(100), "a1".repeat(50)),
            exception: Some(format!("upload failed: {}", "Q".repeat(100))),
            stack: Some("api_key=secret123".to_owned()),
            leaves: vec![(Some("api_key".to_owned()), "secret123".to_owned())],
        };
        let output = processor
            .process_diagnostic(
                &input,
                Policy {
                    redact: true,
                    base64_limit: 20,
                    text_limit: 0,
                },
            )
            .unwrap();
        assert!(output.message.contains("[base64_data truncated: 75B]"));
        assert!(output.message.contains(&"a1".repeat(50)));
        assert!(
            output
                .exception
                .unwrap()
                .contains("[base64_data truncated: 75B]")
        );
        assert_eq!(output.stack.as_deref(), Some(REDACTED));
        assert_eq!(output.leaves, vec![REDACTED]);
    }

    #[test]
    fn access_arguments_keep_encoded_paths_and_drop_decoded_credentials() {
        let processor = Processor::new(16);
        let arguments = vec![
            "/v1/models?filter=gpt%2D4o&page=2".to_owned(),
            "/v1/models?k%65y=sk%2Dabcdefghijklmnopqrstuvwxyz&page=2".to_owned(),
        ];
        assert_eq!(
            processor.scrub_access_arguments(&arguments).unwrap(),
            vec![arguments[0].clone(), "/v1/models?REDACTED".to_owned()]
        );
    }

    #[test]
    fn oversized_sse_message_stack_and_leaves_use_windowed_redaction() {
        let processor = Processor::new(16);
        let head_secret = "sk-rustheadsecret1234567890abcdefghij";
        let tail_secret = "Bearer rusttailbearertoken1234567890abcdef";
        let chunk = r#"data: {"id":"chatcmpl-123","choices":[{"delta":{"content":"Hello world "}}]}

"#;
        let sse = format!(
            "api_key={head_secret} {} Authorization: {tail_secret}",
            chunk.repeat((2 * 1024 * 1024) / chunk.len())
        );
        let input = DiagnosticInput {
            message: sse.clone(),
            exception: None,
            stack: Some(sse.clone()),
            leaves: vec![
                (Some("detail".to_owned()), sse.clone()),
                (Some("api_key".to_owned()), sse),
            ],
        };
        let output = processor
            .process_diagnostic(
                &input,
                Policy {
                    redact: true,
                    base64_limit: 4096,
                    text_limit: 4096,
                },
            )
            .unwrap();
        assert!(output.message.chars().count() <= 4096);
        assert!(!output.message.contains(head_secret));
        assert!(!output.message.contains(tail_secret));
        assert!(output.message.contains(REDACTED));

        let stack = output.stack.unwrap();
        assert!(stack.chars().count() <= 4096);
        assert!(!stack.contains(head_secret));
        assert!(!stack.contains(tail_secret));

        assert!(output.leaves[0].chars().count() <= 4096);
        assert!(!output.leaves[0].contains(head_secret));
        assert!(!output.leaves[0].contains(tail_secret));
        assert_eq!(output.leaves[1], REDACTED);
    }

    #[test]
    fn oversized_pem_bearer_and_prefixed_sensitive_keys_never_leak() {
        let processor = Processor::new(16);
        let pem = format!(
            "key=-----BEGIN RSA PRIVATE KEY-----\n{}-----END RSA PRIVATE KEY-----",
            "MIIEowIBAAKCAQEAsecretpembody0123456789abcdef\n".repeat(600)
        );
        let bearer = format!(
            "Authorization: Bearer {}",
            "secretbearertoken0123456789".repeat(1000)
        );
        let prefixed_value = "sensitive-provider-secret ".repeat(300);
        let input = DiagnosticInput {
            message: pem,
            exception: Some(bearer),
            stack: None,
            leaves: vec![(Some("provider_api_key".to_owned()), prefixed_value)],
        };
        let output = processor
            .process_diagnostic(
                &input,
                Policy {
                    redact: true,
                    base64_limit: 0,
                    text_limit: 1000,
                },
            )
            .unwrap();
        assert!(!output.message.contains("secretpembody"));
        assert!(!output.message.contains("PRIVATE KEY"));
        assert!(output.message.contains(REDACTED));
        let exc = output.exception.unwrap();
        assert!(!exc.contains("secretbearertoken"));
        assert!(exc.contains(REDACTED));
        assert_eq!(output.leaves, vec![REDACTED]);
    }
}
