# Fill German notes with LLM

- `provider`: Which LLM backend is active. Either `gemini` or `openrouter`. Default is `gemini`.
- `providers.gemini.api_key` / `providers.gemini.model`: Google Gemini API key and model name. Default model is `gemini-2.5-flash-preview-09-2025`.
- `providers.openrouter.api_key` / `providers.openrouter.model`: OpenRouter (https://openrouter.ai) API key and model slug, in `vendor/model-name` format (e.g. `openai/gpt-4o-mini`). Browse the full catalog at https://openrouter.ai/models.
- `prompt_core_word`: Base instructions sent to the LLM. The add-on substitutes `{context}` and `{core_word}` and returns JSON with `Usage`, `UsageNotes`, and `Translation`. Shared across both providers.
- `prompt_no_core_word`: Base instructions sent to the LLM. The add-on substitutes `{context}` only and returns JSON with `Usage`, `UsageNotes`, and `Translation`. Shared across both providers.
- `debug_mode`: When `true`, the browser context menu entry becomes "Fill German Fields with LLM (debug)" and, instead of calling the LLM, writes the exact prompt(s) that would have been sent to a `.txt` file under the add-on's `debug_prompts` folder. Default is `false`.

Each provider keeps its own API key and model, so switching `provider` back and forth doesn't lose either one's settings.

These values can also be changed from the add-on's Tools menu via **LLM German Config**.

In each template, keep `{context}` (and `{core_word}`) together on their own line(s), separate from the surrounding instructions. In batch mode the add-on sends the instructions once per batch and only repeats the line(s) containing `{context}`/`{core_word}` per note, instead of repeating the full instructions for every note.
