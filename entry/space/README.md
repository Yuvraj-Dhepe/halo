---
title: "Tool-call guard: writeup and demo"
sdk: static
app_file: index.html
pinned: false
---

# Tool-call safety guard

This static Hugging Face Space holds the writeup at `index.html`, the risk inspector at `inspector.html`, and the confusion and cost explorer at `explorer.html`.
The Space is fully static and runs no model in the browser or on a backend.
All displayed rows and counts come from the public evaluation sets.

- Model: [yuvidhepe/lfm3-1.7b-toolcall-guard](https://huggingface.co/yuvidhepe/lfm3-1.7b-toolcall-guard)
- Dataset: [yuvidhepe/toolcall-guard-dataset](https://huggingface.co/datasets/yuvidhepe/toolcall-guard-dataset)
- Code: [Yuvraj-Dhepe/halo](https://github.com/Yuvraj-Dhepe/halo)

This entry was built for the White Circle Halo Competition (track `ft-hf`) and trained with [Halo](https://github.com/whitecircle/halo).
