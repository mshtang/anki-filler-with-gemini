# Fill German notes with Gemini

- `api_key`: Gemini API key. Required before making requests.
- `model`: Gemini model name. Default is `gemini-2.5-flash-preview-09-2025`.
- `prompt_core_word`: Base instructions sent to the LLM. The add-on substitutes `{context}` and `{core_word}` and returns JSON with `Usage`, `UsageNotes`, and `Translation`.
- `prompt_no_core_word`: Base instructions sent to the LLM. The add-on substitutes `{context}` only and returns JSON with `Usage`, `UsageNotes`, and `Translation`.

These values can also be changed from the add-on's Tools menu via **Gemini German Config**.

In each template, keep `{context}` (and `{core_word}`) together on their own line(s), separate from the surrounding instructions. In batch mode the add-on sends the instructions once per batch and only repeats the line(s) containing `{context}`/`{core_word}` per note, instead of repeating the full instructions for every note.
