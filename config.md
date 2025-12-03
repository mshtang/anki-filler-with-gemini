# Fill German notes with Gemini

- `api_key`: Gemini API key. Required before making requests.
- `model`: Gemini model name. Default is `gemini-2.5-flash-preview-09-2025`.
- `prompt_core_word`: Base instructions sent to the LLM. The add-on appends the Context and CoreWord and returns JSON with `Usage`, `UsageNotes`, and `Translation`.
- `prompt_no_core_word`: Base instructions sent to the LLM. The add-on appends the Context only and returns JSON with `Usage`, `UsageNotes`, and `Translation`.

These values can also be changed from the add-on's Tools menu via **Gemini German Config**.
