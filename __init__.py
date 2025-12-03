import json
import urllib.request
import urllib.error
import os
from aqt import mw, gui_hooks
from aqt.utils import showInfo, showWarning, tooltip
from aqt.qt import *
from aqt.editor import Editor
from aqt.operations import QueryOp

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
# GEMINI API CLIENT (Background Safe)
# -----------------------------------------------------------------------------

def call_gemini(prompt, model_name, api_key):
    """
    Calls the Google Gemini API with the given prompt.
    """
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
    
    headers = {
        "Content-Type": "application/json"
    }
    
    data = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"}
    }
    
    try:
        req = urllib.request.Request(url, data=json.dumps(data).encode('utf-8'), headers=headers, method='POST')
        with urllib.request.urlopen(req) as response:
            result = json.loads(response.read().decode('utf-8'))
            
            candidates = result.get('candidates', [])
            if not candidates: return None
            
            content_parts = candidates[0].get('content', {}).get('parts', [])
            if not content_parts: return None
                
            raw_text = content_parts[0].get('text', '')
            raw_text = raw_text.replace("```json", "").replace("```", "").strip()
            
            return json.loads(raw_text)
            
    except Exception as e:
        # Re-raise to be caught by the background op handler
        raise Exception(f"API Error: {e}")

# -----------------------------------------------------------------------------
# LOGIC HELPER: PROMPT BUILDER
# -----------------------------------------------------------------------------

def build_prompt_for_note_data(context, core_word, config):
    """
    Helper to create the text prompt from raw strings (thread-safe).
    Does NOT access note object directly.
    """
    if not context.strip():
        return None

    if core_word.strip():
        prompt_template = config.get("prompt_core_word")
        return prompt_template.replace("{context}", context).replace("{core_word}", core_word)
    else:
        prompt_template = config.get("prompt_no_core_word")
        return prompt_template.replace("{context}", context)

# -----------------------------------------------------------------------------
# EDITOR BUTTON LOGIC (Async)
# -----------------------------------------------------------------------------

def on_editor_btn_click(editor):
    config = get_config()
    api_key = config.get("api_key")

    if not api_key:
        showWarning("Please configure your Gemini API Key first.")
        return

    note = editor.note
    if not note or note.note_type()['name'] != "German":
        tooltip("Not a 'German' note type.")
        return

    # 1. Extract data needed for background thread
    # We must NOT pass the 'note' object to the background thread (Qt safety)
    context = note['Context']
    core_word = note['CoreWord']
    model_name = config.get("model")

    # 2. Define Background Operation
    # Argument is 'col', but we don't use it here.
    def background_op(col):
        prompt = build_prompt_for_note_data(context, core_word, config)
        if not prompt:
            return None # Nothing to do
        
        return call_gemini(prompt, model_name, api_key)

    # 3. Define Success Handler (Main Thread)
    def on_success(result):
        if not result:
            tooltip("Gemini couldn't process this note (Empty context?).")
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
        
        if updated:
            editor.loadNoteKeepingFocus()
            tooltip("Fields filled by Gemini!")

    # 4. Helper to trigger Op after save
    def on_save_completed():
        op = QueryOp(
            parent=editor.parentWindow,
            op=background_op,
            success=on_success
        )
        # with_progress shows a blocking progress dialog
        op.with_progress("Gemini is thinking...").run_in_background()

    editor.saveNow(on_save_completed)

def add_editor_button(buttons, editor):
    icon_path = ensure_icon_exists()
    b = editor.addButton(
        icon=icon_path,  
        cmd="gemini_fill", 
        func=lambda editor=editor: on_editor_btn_click(editor),
        tip="Fill German Fields with Gemini",
        label=None 
    )
    buttons.append(b)

# -----------------------------------------------------------------------------
# BATCH LOGIC (Async)
# -----------------------------------------------------------------------------

def process_notes(browser, nids):
    if not mw.col:
        return

    config = get_config()
    api_key = config.get("api_key")
    if not api_key:
        showWarning("Configure API Key first.")
        return
    
    model_name = config.get("model")
    BATCH_SIZE = 5

    # 1. Prepare Data (Main Thread)
    # Extract only what we need to avoid accessing 'note' in background
    notes_data = []
    for nid in nids:
        note = mw.col.get_note(nid)
        # Use simple dictionary access to verify note type
        if note.note_type()['name'] == "German":
            notes_data.append({
                "nid": nid,
                "context": note['Context'],
                "core_word": note['CoreWord']
            })

    if not notes_data:
        tooltip("No 'German' notes selected.")
        return

    # 2. Background Operation
    # IMPORTANT: The first argument passed by QueryOp is the Collection object (col).
    # We must not try to call it like a function.
    def background_op(col):
        results = []
        errors = 0
        total_batches = (len(notes_data) + BATCH_SIZE - 1) // BATCH_SIZE
        
        for i in range(0, len(notes_data), BATCH_SIZE):
            chunk = notes_data[i : i + BATCH_SIZE]
            
            # Update progress label on the main thread safely
            current_batch = i // BATCH_SIZE + 1
            label = f"Processing batch {current_batch}/{total_batches}..."
            mw.taskman.run_on_main(lambda: mw.progress.update(label=label))

            # Prepare Batch Prompt
            batch_prompt = (
                "You are a helpful assistant processing a batch of flashcards.\n"
                "OUTPUT FORMAT: Return a single JSON ARRAY containing exactly one JSON object for each input, in order.\n"
                "Do not output markdown.\n\n"
            )
            
            chunk_prompts = []
            for item in chunk:
                p = build_prompt_for_note_data(item['context'], item['core_word'], config)
                chunk_prompts.append(p)
                
            for idx, p in enumerate(chunk_prompts):
                if p: batch_prompt += f"--- ITEM {idx} ---\n{p}\n\n"

            try:
                # API Call
                response = call_gemini(batch_prompt, model_name, api_key)
                
                # Match results to NIDs
                if isinstance(response, list):
                    for idx, res_item in enumerate(response):
                        if idx < len(chunk) and isinstance(res_item, dict):
                            results.append({
                                "nid": chunk[idx]["nid"],
                                "data": res_item
                            })
                else:
                    errors += len(chunk)
            except Exception as e:
                print(f"Batch failed: {e}")
                errors += len(chunk)

        return {"results": results, "errors": errors}

    # 3. Success Handler (Main Thread)
    def on_success(return_value):
        results = return_value["results"]
        errors = return_value["errors"]
        
        updated_count = 0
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
            except:
                pass # Note might have been deleted

        tooltip(f"Finished: {updated_count} updated, {errors} failed.")
        
        # mw.reset() causes the main window to steal focus.
        # Use mw.requireReset() to schedule an update for the main window later.
        mw.requireReset()
        
        # Explicitly refresh just the Browser to show changes immediately
        if browser:
            browser.model.reset()

    # 4. Run
    op = QueryOp(
        parent=browser,
        op=background_op,
        success=on_success
    )
    op.with_progress("Processing notes with Gemini...").run_in_background()

# -----------------------------------------------------------------------------
# SETTINGS & HOOKS
# -----------------------------------------------------------------------------

class ConfigDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Gemini German Add-on Settings")
        self.resize(600, 500)
        self.conf = get_config()
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout()
        layout.addWidget(QLabel("Google Gemini API Key:"))
        self.api_key_input = QLineEdit()
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_input.setText(self.conf.get("api_key", ""))
        layout.addWidget(self.api_key_input)

        layout.addWidget(QLabel("Model Name:"))
        self.model_input = QLineEdit()
        self.model_input.setText(self.conf.get("model", "gemini-2.5-flash-preview-09-2025"))
        layout.addWidget(self.model_input)

        tabs = QTabWidget()
        self.prompt_core_edit = QTextEdit()
        self.prompt_core_edit.setText(self.conf.get("prompt_core_word", ""))
        tabs.addTab(self.prompt_core_edit, "Prompt (With CoreWord)")
        
        self.prompt_no_core_edit = QTextEdit()
        self.prompt_no_core_edit.setText(self.conf.get("prompt_no_core_word", ""))
        tabs.addTab(self.prompt_no_core_edit, "Prompt (Empty CoreWord)")
        
        layout.addWidget(tabs)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)
        self.setLayout(layout)

    def accept(self):
        self.conf["api_key"] = self.api_key_input.text().strip()
        self.conf["model"] = self.model_input.text().strip()
        self.conf["prompt_core_word"] = self.prompt_core_edit.toPlainText()
        self.conf["prompt_no_core_word"] = self.prompt_no_core_edit.toPlainText()
        write_config(self.conf)
        super().accept()

def open_settings():
    mw.gemini_config = ConfigDialog(mw)
    mw.gemini_config.show()

def on_browser_context_menu(browser, menu):
    nids = browser.selectedNotes()
    if not nids: return
    action = menu.addAction("Fill German Fields with Gemini")
    # Using a safe lambda to avoid passing the 'triggered' boolean to process_notes
    action.triggered.connect(lambda _, b=browser, n=nids: process_notes(b, n))

# Hooks
action = QAction("Gemini German Config", mw)
action.triggered.connect(open_settings)
mw.form.menuTools.addAction(action)

gui_hooks.browser_will_show_context_menu.append(on_browser_context_menu)
gui_hooks.editor_did_init_buttons.append(add_editor_button)