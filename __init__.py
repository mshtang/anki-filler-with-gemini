import json
import re
import urllib.request
import urllib.error
import os
import logging
import datetime
from aqt import mw, gui_hooks
from aqt.utils import showInfo, showWarning, tooltip
from aqt.qt import *
from aqt.editor import Editor
from aqt.operations import QueryOp

ADDON_DIR = os.path.dirname(__file__)
LOG_PATH = os.path.join(ADDON_DIR, "gemini_addon.log")

NOTE_TYPE_NAME = "German Sentence"

logger = logging.getLogger("gemini_german_addon")
logger.setLevel(logging.DEBUG)

if not logger.handlers:
    old_log_path = LOG_PATH + ".old"
    try:
        if os.path.exists(LOG_PATH):
            if os.path.exists(old_log_path):
                os.remove(old_log_path)
            os.rename(LOG_PATH, old_log_path)
    except OSError:
        # Best-effort: if rotation fails for any reason (e.g. file locked),
        # just fall through and let the FileHandler below start a fresh file
        # anyway rather than blocking add-on load.
        pass

    file_handler = logging.FileHandler(LOG_PATH, mode="w", encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

# -----------------------------------------------------------------------------
# CONFIGURATION MANAGER
# -----------------------------------------------------------------------------

def get_config():
    return mw.addonManager.getConfig(__name__)

def write_config(conf):
    mw.addonManager.writeConfig(__name__, conf)

# -----------------------------------------------------------------------------
# ICON GENERATION
# -----------------------------------------------------------------------------

def ensure_icon_exists():
    """Creates a simple SVG icon if it doesn't exist."""
    addon_path = os.path.dirname(__file__)
    icon_path = os.path.join(addon_path, "gemini_icon.svg")
    
    if not os.path.exists(icon_path):
        svg_content = """<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3-1.912 5.813a2 2 0 0 1-1.275 1.275L3 12l5.813 1.912a2 2 0 0 1 1.275 1.275L12 21l1.912-5.813a2 2 0 0 1 1.275-1.275L21 12l-5.813-1.912a2 2 0 0 1-1.275-1.275L12 3Z"/></svg>"""
        with open(icon_path, "w") as f:
            f.write(svg_content)
    return icon_path

# -----------------------------------------------------------------------------
# LLM API CLIENTS (Background Safe)
# -----------------------------------------------------------------------------

PROVIDER_DISPLAY_NAMES = {"gemini": "Google Gemini", "openrouter": "OpenRouter"}


def _post_json_request(url, headers, payload, provider_label):
    """POSTs payload as JSON, returns the parsed top-level response dict.
    Shared HTTPError/URLError/catch-all handling so each provider function
    doesn't need to duplicate this scaffolding."""
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), headers=headers, method='POST')
        with urllib.request.urlopen(req) as response:
            return json.loads(response.read().decode('utf-8'))

    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode('utf-8')
        except Exception:
            pass
        logger.error(f"HTTPError {e.code} calling {provider_label}: {body[:1000]}")
        raise Exception(f"API HTTP Error {e.code}: {body[:300]}")

    except urllib.error.URLError as e:
        logger.error(f"URLError calling {provider_label}: {e.reason}")
        raise Exception(f"Network error reaching {provider_label} API: {e.reason}")

    except Exception as e:
        logger.error(f"Unexpected error calling {provider_label}: {e}")
        raise Exception(f"API Error: {e}")


def _extract_json_from_text(raw_text, source_label):
    """Strips ```json / ``` markdown fences and parses the result as JSON."""
    raw_text = raw_text.replace("```json", "").replace("```", "").strip()
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError as je:
        logger.error(
            f"JSON parse failed for {source_label}: {je}. Raw text from model "
            f"(first 1000 chars): {raw_text[:1000]}"
        )
        raise Exception(f"Could not parse model output as JSON: {je}")


def call_gemini(prompt, model_name, api_key, max_output_tokens=None):
    """
    Calls the Google Gemini API with the given prompt.

    max_output_tokens: if not set, the API falls back to the model's own
    default cap, which varies by model and isn't visible to us -- this is
    what caused silent truncation on large batches previously. Passing an
    explicit value here means we know our real ceiling instead of guessing.
    Check the current docs for your specific model's actual maximum, since
    this varies and can change: https://ai.google.dev/gemini-api/docs/models
    """
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"

    headers = {
        "Content-Type": "application/json"
    }

    generation_config = {"responseMimeType": "application/json"}
    if max_output_tokens:
        generation_config["maxOutputTokens"] = max_output_tokens

    data = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": generation_config
    }

    logger.debug(
        f"Calling Gemini model='{model_name}', prompt_len={len(prompt)}, "
        f"max_output_tokens={max_output_tokens}"
    )

    result = _post_json_request(url, headers, data, "Gemini")

    candidates = result.get('candidates', [])
    if not candidates:
        logger.warning(f"No candidates in Gemini response. Full response: {result}")
        return None

    finish_reason = candidates[0].get('finishReason')
    if finish_reason == 'MAX_TOKENS':
        logger.error(
            f"Gemini response was TRUNCATED (finishReason=MAX_TOKENS). "
            f"max_output_tokens was {max_output_tokens}. The batch/prompt "
            f"was too large for this call -- reduce batch size or raise "
            f"max_output_tokens."
        )
        raise Exception(
            "Response truncated by model's output token limit (finishReason=MAX_TOKENS). "
            "Batch was too large for one call."
        )

    content_parts = candidates[0].get('content', {}).get('parts', [])
    if not content_parts:
        logger.warning(f"No content parts in Gemini candidate. Full candidate: {candidates[0]}")
        return None

    return _extract_json_from_text(content_parts[0].get('text', ''), "Gemini")


def call_openrouter(prompt, model_name, api_key, max_output_tokens=None):
    """
    Calls OpenRouter's OpenAI-compatible Chat Completions API with the given prompt.

    response_format (JSON mode) is honored on a best-effort basis -- support
    depends on whichever underlying model OpenRouter routes the request to.
    A model that ignores it just returns non-JSON text, which surfaces as a
    normal "could not parse as JSON" error below.
    """
    url = "https://openrouter.ai/api/v1/chat/completions"

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }

    data = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
    }
    if max_output_tokens:
        data["max_tokens"] = max_output_tokens

    logger.debug(
        f"Calling OpenRouter model='{model_name}', prompt_len={len(prompt)}, "
        f"max_output_tokens={max_output_tokens}"
    )

    result = _post_json_request(url, headers, data, "OpenRouter")

    if result.get('error'):
        logger.error(f"OpenRouter returned an error object: {result['error']}")
        raise Exception(f"OpenRouter API error: {result['error']}")

    choices = result.get('choices', [])
    if not choices:
        logger.warning(f"No choices in OpenRouter response. Full response: {result}")
        return None

    finish_reason = choices[0].get('finish_reason')
    if finish_reason == 'length':
        logger.error(
            f"OpenRouter response was TRUNCATED (finish_reason=length). "
            f"max_output_tokens was {max_output_tokens}. The batch/prompt "
            f"was too large for this call -- reduce batch size or raise "
            f"max_output_tokens."
        )
        raise Exception(
            "Response truncated by model's output token limit (finish_reason=length). "
            "Batch was too large for one call."
        )

    raw_text = choices[0].get('message', {}).get('content', '') or ''
    return _extract_json_from_text(raw_text, "OpenRouter")


def get_active_provider_settings(config):
    """Returns (provider, api_key, model_name) for the currently active provider."""
    provider = config.get("provider", "gemini")
    provider_conf = config.get("providers", {}).get(provider, {})
    return provider, provider_conf.get("api_key", ""), provider_conf.get("model", "")


def call_llm(prompt, config, max_output_tokens=None):
    """Dispatches to the active provider's API client."""
    provider, api_key, model_name = get_active_provider_settings(config)
    if provider == "gemini":
        return call_gemini(prompt, model_name, api_key, max_output_tokens=max_output_tokens)
    if provider == "openrouter":
        return call_openrouter(prompt, model_name, api_key, max_output_tokens=max_output_tokens)
    raise Exception(f"Unknown provider: {provider!r}")

# -----------------------------------------------------------------------------
# LOGIC HELPER: PROMPT BUILDER
# -----------------------------------------------------------------------------

def build_prompt_for_note_data(context, core_word, config):
    if not context.strip():
        logger.warning("build_prompt_for_note_data called with empty context; skipping.")
        return None

    if core_word.strip():
        prompt_template = config.get("prompt_core_word")
        if not prompt_template:
            logger.error("Config key 'prompt_core_word' is missing or empty.")
            return None
        return prompt_template.replace("{context}", context).replace("{core_word}", core_word)
    else:
        prompt_template = config.get("prompt_no_core_word")
        if not prompt_template:
            logger.error("Config key 'prompt_no_core_word' is missing or empty.")
            return None
        return prompt_template.replace("{context}", context)

_PLACEHOLDER_RE = re.compile(r"\{context\}|\{core_word\}")


def split_prompt_template(template):
    """
    Splits a configured prompt template into the static instructions (identical
    for every note) and the short per-item block holding the {context}/
    {core_word} placeholders.

    Used for batch requests: with a single template, build_prompt_for_note_data
    would render the full instructions (which can be thousands of characters)
    once per note in the chunk, so a 100-note batch could repeat the same
    instructions 100 times. Splitting lets the batch prompt state the
    instructions once per template and follow with just the short per-item
    blocks. Returns (rules_text, None) if no placeholder is found, signaling
    callers that the template can't be split.
    """
    lines = template.split("\n")
    placeholder_lines = [i for i, line in enumerate(lines) if _PLACEHOLDER_RE.search(line)]
    if not placeholder_lines:
        return template.strip(), None

    start, end = placeholder_lines[0], placeholder_lines[-1]
    item_template = "\n".join(lines[start:end + 1]).strip()
    rules_template = "\n".join(lines[:start] + lines[end + 1:]).strip()
    rules_template = re.sub(r"\n{3,}", "\n\n", rules_template)
    return rules_template, item_template

# -----------------------------------------------------------------------------
# EDITOR BUTTON LOGIC (Async)
# -----------------------------------------------------------------------------

def on_editor_btn_click(editor):
    config = get_config()
    provider, api_key, model_name = get_active_provider_settings(config)
    provider_display = PROVIDER_DISPLAY_NAMES.get(provider, provider)

    if not api_key:
        logger.warning(f"Editor button clicked but no {provider_display} API key configured.")
        showWarning(f"Please configure your {provider_display} API Key first.")
        return

    note = editor.note
    if not note or note.note_type()['name'] != NOTE_TYPE_NAME:
        logger.debug(f"Editor button clicked on non-'{NOTE_TYPE_NAME}' note type: {note.note_type()['name'] if note else None}")
        tooltip(f"Not a '{NOTE_TYPE_NAME}' note type.")
        return

    context = note['Context']
    core_word = note['CoreWord']

    logger.debug(f"Processing single note nid={note.id}, core_word='{core_word}', provider={provider}")

    def background_op(col):
        prompt = build_prompt_for_note_data(context, core_word, config)
        if not prompt:
            return None

        return call_llm(prompt, config, max_output_tokens=65536)

    def on_success(result):
        if not result:
            logger.warning(f"Empty/None result for nid={note.id}.")
            tooltip(f"{provider_display} couldn't process this note (Empty context?).")
            return

        updated = False

        if 'Usage' in result:
            note['Usage'] = result['Usage']
            updated = True
        if 'UsageNotes' in result:
            note['UsageNotes'] = result['UsageNotes']
            updated = True
        if 'Translation' in result:
            note['Translation'] = result['Translation']
            updated = True

        missing_keys = [k for k in ('Usage', 'UsageNotes', 'Translation') if k not in result]
        if missing_keys:
            logger.warning(f"Model response for nid={note.id} was missing keys: {missing_keys}. Full response: {result}")

        if updated:
            mw.col.update_note(note)
            editor.loadNoteKeepingFocus()
            tooltip(f"Fields filled by {provider_display}!")
        else:
            logger.warning(f"No recognized keys in model response for nid={note.id}. Full response: {result}")

    def on_failure(exc):
        logger.error(f"Failed processing nid={note.id}: {exc}")
        showWarning(f"{provider_display} request failed:\n\n{exc}\n\nSee gemini_addon.log in the add-on folder for details.")

    def on_save_completed():
        op = QueryOp(
            parent=editor.parentWindow,
            op=background_op,
            success=on_success
        )
        op.failure(on_failure)
        op.with_progress(f"{provider_display} is thinking...").run_in_background()

    editor.saveNow(on_save_completed)

def add_editor_button(buttons, editor):
    icon_path = ensure_icon_exists()
    b = editor.addButton(
        icon=icon_path,  
        cmd="gemini_fill", 
        func=lambda editor=editor: on_editor_btn_click(editor),
        tip="Fill German Fields with LLM",
        label=None 
    )
    buttons.append(b)

# -----------------------------------------------------------------------------
# BATCH LOGIC (Async)
# -----------------------------------------------------------------------------

def collect_notes_data(nids):
    """Reads Context/CoreWord for each selected note, skipping non-matching note types.
    Shared by the real batch run and debug mode so both operate on the exact same input."""
    CONTEXT_LENGTH_WARN_THRESHOLD = 2000  # characters

    notes_data = []
    skipped_wrong_type = 0
    for nid in nids:
        note = mw.col.get_note(nid)
        if note.note_type()['name'] == NOTE_TYPE_NAME:
            raw_context = note['Context']

            if len(raw_context) > CONTEXT_LENGTH_WARN_THRESHOLD:
                logger.warning(
                    f"nid={nid}: Context field is {len(raw_context)} chars, far longer than a "
                    f"typical sentence (>{CONTEXT_LENGTH_WARN_THRESHOLD}). Likely an extraction "
                    f"glitch grabbing far more text than intended -- worth checking this note "
                    f"manually. First 200 chars: {raw_context[:200]!r}"
                )

            notes_data.append({
                "nid": nid,
                "context": raw_context,
                "core_word": note['CoreWord']
            })
        else:
            skipped_wrong_type += 1

    if skipped_wrong_type:
        logger.debug(f"Skipped {skipped_wrong_type} selected notes that are not '{NOTE_TYPE_NAME}' note type.")

    return notes_data


def build_chunk_prompt(chunk, config):
    """
    Builds the batch prompt for a chunk of notes_data items, returns (prompt, included_nids).
    Shared by the real batch run and debug mode's prompt dump, so the file debug mode saves
    is exactly what would have been sent to the model.
    """
    # Split each configured template once (not per note) into its static
    # instructions and its short per-item block, so the batch prompt can
    # state the instructions once per template instead of once per note.
    core_rules, core_item_tmpl = split_prompt_template(config.get("prompt_core_word") or "")
    no_core_rules, no_core_item_tmpl = split_prompt_template(config.get("prompt_no_core_word") or "")

    batch_prompt = (
        "You are a helpful assistant processing a batch of flashcards.\n"
        "Each item below is tagged with an 'id'. For each item, produce one JSON object "
        "with an 'id' field matching the item's id, plus the requested fields.\n"
        "OUTPUT FORMAT: Return a single JSON ARRAY of these objects. The array does not "
        "need to preserve input order, but every object MUST include the correct 'id'.\n"
        "The source sentences may be from dialogue-heavy fiction and contain quoted "
        "speech. Any literal double-quote character that appears inside a JSON string value "
        "(e.g. quoted dialogue within a Translation) MUST be escaped as \\\" -- this is required "
        "for valid JSON and is a common source of errors, so double check it carefully to make sure the json is **valid**.\n"
        "Do not output markdown.\n\n"
    )

    included_nids = []
    groups = (
        ("items WITH a CoreWord", "prompt_core_word", core_rules, core_item_tmpl,
         [item for item in chunk if item['core_word'].strip()]),
        ("items WITHOUT a CoreWord", "prompt_no_core_word", no_core_rules, no_core_item_tmpl,
         [item for item in chunk if not item['core_word'].strip()]),
    )
    for label, config_key, rules, item_tmpl, group_items in groups:
        if not group_items:
            continue
        if not item_tmpl:
            logger.error(
                f"Config key '{config_key}' is missing, empty, or has no '{{context}}' "
                f"placeholder; skipping {len(group_items)} {label}."
            )
            continue

        batch_prompt += (
            f"=== INSTRUCTIONS FOR {label.upper()} "
            f"(apply to every item below, until the next INSTRUCTIONS section) ===\n"
            f"{rules}\n\n"
        )
        for item in group_items:
            if not item['context'].strip():
                logger.warning(f"nid={item['nid']}: skipped (empty context), not sent to model.")
                continue
            rendered = item_tmpl.replace("{context}", item['context'])
            if item['core_word'].strip():
                rendered = rendered.replace("{core_word}", item['core_word'])
            batch_prompt += f"--- ITEM id={item['nid']} ---\n{rendered}\n\n"
            included_nids.append(item['nid'])

    return batch_prompt, included_nids


def process_notes(browser, nids):
    if not mw.col:
        return

    config = get_config()
    provider, api_key, model_name = get_active_provider_settings(config)
    provider_display = PROVIDER_DISPLAY_NAMES.get(provider, provider)
    if not api_key:
        logger.warning(f"Batch process triggered but no {provider_display} API key configured.")
        showWarning(f"Configure your {provider_display} API Key first.")
        return

    BATCH_SIZE = 100

    notes_data = collect_notes_data(nids)

    if not notes_data:
        logger.warning(f"Batch process: no '{NOTE_TYPE_NAME}' notes found in selection.")
        tooltip(f"No '{NOTE_TYPE_NAME}' notes selected.")
        return

    logger.debug(
        f"Starting batch process for {len(notes_data)} notes, provider={provider}, "
        f"model='{model_name}', batch_size={BATCH_SIZE}"
    )

    def background_op(col):
        results = []
        errors = 0
        cancelled = False
        total_batches = (len(notes_data) + BATCH_SIZE - 1) // BATCH_SIZE

        MAX_OUTPUT_TOKENS = 65536

        def process_chunk(chunk, depth=0):
            indent = "  " * depth
            batch_prompt, included_nids = build_chunk_prompt(chunk, config)

            if not included_nids:
                return [], 0

            SAME_SIZE_ATTEMPTS = 2
            last_exception = None

            for attempt in range(1, SAME_SIZE_ATTEMPTS + 1):
                try:
                    response = call_llm(batch_prompt, config, max_output_tokens=MAX_OUTPUT_TOKENS)

                    if not isinstance(response, list):
                        raise Exception(
                            f"Expected a JSON array, got type {type(response).__name__}. "
                            f"Raw value: {str(response)[:500]}"
                        )

                    if len(response) != len(included_nids):
                        logger.warning(
                            f"{indent}Chunk of {len(chunk)}: sent {len(included_nids)} items, "
                            f"got {len(response)} back. Matching by id; unmatched items will be skipped."
                        )

                    included_nid_set = set(included_nids)
                    matched_nids = set()
                    chunk_results = []
                    chunk_errors = 0
                    for res_item in response:
                        if not isinstance(res_item, dict):
                            logger.warning(f"{indent}Response item was not a dict: {res_item!r}")
                            continue

                        res_id = res_item.get('id')
                        matched_nid = None
                        for nid in included_nid_set:
                            if str(nid) == str(res_id):
                                matched_nid = nid
                                break

                        if matched_nid is None:
                            logger.warning(f"{indent}Response item had unrecognized id={res_id!r}, discarding: {res_item}")
                            chunk_errors += 1
                            continue

                        chunk_results.append({"nid": matched_nid, "data": res_item})
                        matched_nids.add(matched_nid)

                    unmatched = included_nid_set - matched_nids
                    if unmatched:
                        logger.warning(f"{indent}No response received for nids {unmatched}.")
                        chunk_errors += len(unmatched)

                    return chunk_results, chunk_errors

                except Exception as e:
                    last_exception = e
                    if attempt < SAME_SIZE_ATTEMPTS:
                        logger.warning(
                            f"{indent}Chunk of {len(chunk)} failed on attempt {attempt}/{SAME_SIZE_ATTEMPTS} "
                            f"({e}); retrying same chunk once before splitting."
                        )

            e = last_exception
            if len(chunk) <= 1:
                nid = chunk[0]['nid']
                context_len = len(chunk[0]['context'])
                logger.error(
                    f"{indent}nid={nid} failed even alone after {SAME_SIZE_ATTEMPTS} attempts "
                    f"(context length {context_len} chars): {e}. This note likely needs manual "
                    f"attention (e.g. its Context is too long, or content triggered a model error)."
                )
                return [], len(included_nids)

            logger.warning(
                f"{indent}Chunk of {len(chunk)} failed after {SAME_SIZE_ATTEMPTS} attempts ({e}); "
                f"splitting into two halves and retrying."
            )
            mid = len(chunk) // 2
            left_results, left_errors = process_chunk(chunk[:mid], depth + 1)
            right_results, right_errors = process_chunk(chunk[mid:], depth + 1)
            return left_results + right_results, left_errors + right_errors

        for i in range(0, len(notes_data), BATCH_SIZE):
            if mw.progress.want_cancel():
                logger.debug(f"Batch processing cancelled by user after {i} of {len(notes_data)} notes.")
                cancelled = True
                break

            chunk = notes_data[i : i + BATCH_SIZE]
            
            current_batch = i // BATCH_SIZE + 1
            label = f"Processing batch {current_batch}/{total_batches}..."
            mw.taskman.run_on_main(lambda label=label: mw.progress.update(label=label))

            chunk_results, chunk_errors = process_chunk(chunk)
            results.extend(chunk_results)
            errors += chunk_errors

        return {"results": results, "errors": errors, "cancelled": cancelled}

    def on_success(return_value):
        results = return_value["results"]
        errors = return_value["errors"]
        cancelled = return_value.get("cancelled", False)
        
        updated_count = 0
        failed_writes = 0
        for item in results:
            try:
                note = mw.col.get_note(item["nid"])
                data = item["data"]

                changed = False

                if 'Usage' in data:
                    note['Usage'] = data['Usage']
                    changed = True
                if 'UsageNotes' in data: 
                    note['UsageNotes'] = data['UsageNotes']
                    changed = True
                if 'Translation' in data: 
                    note['Translation'] = data['Translation']
                    changed = True
                
                if changed:
                    mw.col.update_note(note)
                    updated_count += 1
                else:
                    logger.warning(f"nid={item['nid']}: no recognized keys in response data: {data}")
            except Exception as e:
                failed_writes += 1
                logger.error(f"Failed to write result for nid={item.get('nid')}: {e}")

        logger.debug(
            f"Batch process finished: {updated_count} updated, {errors} API-level errors, "
            f"{failed_writes} write-level errors, cancelled={cancelled}."
        )
        if cancelled:
            tooltip(f"Cancelled. {updated_count} updated before stopping, {errors} failed.")
        else:
            tooltip(f"Finished: {updated_count} updated, {errors} failed.")
        
        mw.requireReset()
        
        if browser:
            browser.model.reset()

    def on_failure(exc):
        logger.error(f"Batch process failed at the top level: {exc}")
        showWarning(f"Batch processing failed:\n\n{exc}\n\nSee gemini_addon.log in the add-on folder for details.")

    # 4. Run
    op = QueryOp(
        parent=browser,
        op=background_op,
        success=on_success
    )
    op.failure(on_failure)
    op.with_progress(f"Processing notes with {provider_display}...").run_in_background()

# -----------------------------------------------------------------------------
# SETTINGS & HOOKS
# -----------------------------------------------------------------------------

MODEL_PRESETS = {
    "gemini": [
        "gemini-3.6-flash",
        "gemini-3.5-flash-lite",
    ],
    "openrouter": [
        "openai/gpt-4o-mini",
        "openai/gpt-4o",
        "google/gemini-2.5-flash",
        "anthropic/claude-3.5-sonnet",
        "deepseek/deepseek-chat",
    ],
}


class ConfigDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("LLM German Add-on Settings")
        self.resize(600, 560)
        self.conf = get_config()
        self.setup_ui()

    def _build_provider_page(self, provider):
        provider_conf = self.conf.get("providers", {}).get(provider, {})
        display_name = PROVIDER_DISPLAY_NAMES[provider]

        page = QWidget()
        page_layout = QVBoxLayout()
        page_layout.setContentsMargins(0, 0, 0, 0)

        page_layout.addWidget(QLabel(f"{display_name} API Key:"))
        api_key_input = QLineEdit()
        api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        api_key_input.setText(provider_conf.get("api_key", ""))
        page_layout.addWidget(api_key_input)

        page_layout.addWidget(QLabel("Model:"))
        model_combo = QComboBox()
        model_combo.setEditable(True)
        model_combo.addItems(MODEL_PRESETS[provider])
        current_model = provider_conf.get("model", "")
        if current_model:
            index = model_combo.findText(current_model)
            if index >= 0:
                model_combo.setCurrentIndex(index)
            else:
                model_combo.setCurrentText(current_model)
        page_layout.addWidget(model_combo)

        page.setLayout(page_layout)
        return page, api_key_input, model_combo

    def setup_ui(self):
        layout = QVBoxLayout()

        layout.addWidget(QLabel("LLM Provider:"))
        self.provider_combo = QComboBox()
        for provider, display_name in PROVIDER_DISPLAY_NAMES.items():
            self.provider_combo.addItem(display_name, provider)
        layout.addWidget(self.provider_combo)

        self.provider_stack = QStackedWidget()
        gemini_page, self.gemini_api_key_input, self.gemini_model_combo = self._build_provider_page("gemini")
        openrouter_page, self.openrouter_api_key_input, self.openrouter_model_combo = self._build_provider_page("openrouter")
        self.provider_stack.addWidget(gemini_page)
        self.provider_stack.addWidget(openrouter_page)
        layout.addWidget(self.provider_stack)

        self.provider_combo.currentIndexChanged.connect(self.provider_stack.setCurrentIndex)
        active_provider = self.conf.get("provider", "gemini")
        active_index = self.provider_combo.findData(active_provider)
        if active_index >= 0:
            self.provider_combo.setCurrentIndex(active_index)
            self.provider_stack.setCurrentIndex(active_index)

        hint = QLabel(
            "Tip: whichever line(s) contain {context} / {core_word} are treated as the "
            "per-note data. In batch mode, everything else in the prompt (the instructions) "
            "is sent once per batch instead of once per note, so keep {context} and "
            "{core_word} together on their own line(s), separate from the instructions."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        tabs = QTabWidget()
        self.prompt_core_edit = QTextEdit()
        self.prompt_core_edit.setText(self.conf.get("prompt_core_word", ""))
        tabs.addTab(self.prompt_core_edit, "Prompt (With CoreWord)")

        self.prompt_no_core_edit = QTextEdit()
        self.prompt_no_core_edit.setText(self.conf.get("prompt_no_core_word", ""))
        tabs.addTab(self.prompt_no_core_edit, "Prompt (Empty CoreWord)")

        layout.addWidget(tabs)

        self.debug_mode_checkbox = QCheckBox(
            "Debug mode (context menu saves the prompt to a file instead of calling the LLM)"
        )
        self.debug_mode_checkbox.setChecked(self.conf.get("debug_mode", False))
        layout.addWidget(self.debug_mode_checkbox)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)
        self.setLayout(layout)

    def accept(self):
        self.conf["provider"] = self.provider_combo.currentData()
        self.conf.setdefault("providers", {})
        self.conf["providers"].setdefault("gemini", {})
        self.conf["providers"].setdefault("openrouter", {})
        self.conf["providers"]["gemini"]["api_key"] = self.gemini_api_key_input.text().strip()
        self.conf["providers"]["gemini"]["model"] = self.gemini_model_combo.currentText().strip()
        self.conf["providers"]["openrouter"]["api_key"] = self.openrouter_api_key_input.text().strip()
        self.conf["providers"]["openrouter"]["model"] = self.openrouter_model_combo.currentText().strip()
        self.conf["prompt_core_word"] = self.prompt_core_edit.toPlainText()
        self.conf["prompt_no_core_word"] = self.prompt_no_core_edit.toPlainText()
        self.conf["debug_mode"] = self.debug_mode_checkbox.isChecked()
        write_config(self.conf)
        logger.debug(
            f"Config updated via settings dialog (active provider: {self.conf['provider']}, "
            f"debug_mode={self.conf['debug_mode']})."
        )
        super().accept()

def open_settings():
    mw.gemini_config = ConfigDialog(mw)
    mw.gemini_config.show()

# -----------------------------------------------------------------------------
# DEBUG MODE
# -----------------------------------------------------------------------------

DEBUG_PROMPTS_DIR = os.path.join(ADDON_DIR, "debug_prompts")


def debug_dump_prompts(browser, nids):
    """Builds the same batch prompt(s) process_notes would send, but writes them
    to a local file instead of calling the LLM."""
    if not mw.col:
        return

    config = get_config()
    notes_data = collect_notes_data(nids)

    if not notes_data:
        logger.warning(f"Debug mode: no '{NOTE_TYPE_NAME}' notes found in selection.")
        tooltip(f"No '{NOTE_TYPE_NAME}' notes selected.")
        return

    BATCH_SIZE = 100
    total_batches = (len(notes_data) + BATCH_SIZE - 1) // BATCH_SIZE
    prompt_blocks = []
    for i in range(0, len(notes_data), BATCH_SIZE):
        chunk = notes_data[i:i + BATCH_SIZE]
        prompt, included_nids = build_chunk_prompt(chunk, config)
        if not included_nids:
            continue
        batch_num = i // BATCH_SIZE + 1
        header = f"===== BATCH {batch_num}/{total_batches} ({len(included_nids)} notes) =====\n"
        prompt_blocks.append(header + prompt)

    if not prompt_blocks:
        logger.warning("Debug mode: nothing to save (all selected notes have empty Context).")
        tooltip("Nothing to save (selected notes have empty Context).")
        return

    os.makedirs(DEBUG_PROMPTS_DIR, exist_ok=True)
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    file_path = os.path.join(DEBUG_PROMPTS_DIR, f"prompt_{timestamp}.txt")

    with open(file_path, "w", encoding="utf-8") as f:
        f.write("\n\n".join(prompt_blocks))

    logger.debug(
        f"Debug mode: saved {len(prompt_blocks)} batch prompt(s) for {len(notes_data)} notes to {file_path}"
    )
    tooltip(f"Debug mode: prompt saved to {file_path}")

def on_browser_context_menu(browser, menu):
    nids = browser.selectedNotes()
    if not nids: return
    config = get_config()
    if config.get("debug_mode", False):
        action = menu.addAction("Fill German Fields with LLM (debug)")
        action.triggered.connect(lambda _, b=browser, n=nids: debug_dump_prompts(b, n))
    else:
        action = menu.addAction("Fill German Fields with LLM")
        action.triggered.connect(lambda _, b=browser, n=nids: process_notes(b, n))

# Hooks
action = QAction("LLM German Config", mw)
action.triggered.connect(open_settings)
mw.form.menuTools.addAction(action)

gui_hooks.browser_will_show_context_menu.append(on_browser_context_menu)
gui_hooks.editor_did_init_buttons.append(add_editor_button)

logger.debug("Gemini German add-on loaded.")
