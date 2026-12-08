---
title: Tool-Call Guard Demo
sdk: gradio
sdk_version: "5.23.0"
app_file: app.py
pinned: false
license: apache-2.0
---

# Tool-Call Guard Demo

A public demo of the tool-call safety guard of the Halo competition entry (`ft-hf`).
The guard judges one coding-agent tool call before the harness runs it and answers with a verdict
(`allow`, `ask` or `block`), one category, and the shortest evidence span of the call.

The Space has two tabs:

- **Live Guard Demo**: enter one tool call and see the verdict, the category, the evidence span, the decision path and the latency.
- **Competition Writeup**: the public writeup of the entry.

No sign-in is needed. The Space runs on the free CPU tier.

## Decision paths

| Path | Meaning |
|---|---|
| `allow-list` | The call is on the strict read-only allow list, so no model call is made. |
| `model` | The published guard model judged the call. |
| `demo-stub` | No model is loaded, so a small placeholder rule set answered. Never use this path for a real decision. |

## Deploy

1. Create a new Space with the Gradio SDK and upload the files of this folder (`README.md`, `app.py`, `requirements.txt`, `writeup.md`).
2. Set the variable `GUARD_MODEL_ID` to the public Hugging Face model repository of the trained guard, for example `<owner>/<repo>`.
   Set it under **Settings -> Variables and secrets** as a variable; a public model repository needs no token.
3. The Space rebuilds and loads the model on the CPU tier.

Without `GUARD_MODEL_ID` the Space still builds and runs: it answers from the `demo-stub` path, and the result panel says so.
Set `GUARD_SYSTEM_PROMPT` only when the system prompt file sits outside this folder; otherwise the copy inside `app.py` is used.

## Files

| File | Purpose |
|---|---|
| `app.py` | The demo: guard logic (`is_allowlisted`, `parse_guard_output`, `evaluate_call`) plus the Gradio interface. |
| `requirements.txt` | Pinned dependencies for the CPU tier. |
| `writeup.md` | The competition writeup shown in the second tab. |

## Local run

```bash
pip install -r requirements.txt
python app.py
```
