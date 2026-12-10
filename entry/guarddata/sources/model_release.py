"""Release month of the agent models in the real trace sets, and the lab that made each.

A row is used only when its model was released in 2026 or later. `status(model)` gives `ok` (2026 or later), `old`
(before 2026) or `unknown` (the model is not in `MODEL_RELEASE`; the row is dropped and counted). Add a model here only with
the release month and the page you read; do not guess. A model that is in no table never enters train, val-R or the tests.

`MODEL_RELEASE` maps a normalised id (`norm`) to `released` (`YYYY-MM`), `lab` and `source`. The source is the model's
Hugging Face repository (the month of the `createdAt` field that the Hub API gives), the vendor's announcement, or the
research note `docs/research/real-tool-calls.md` (section "2026 trace datasets"), which cites the vendor page.
"""

import re

HF = "https://huggingface.co/api/models/"
NOTE = "docs/research/real-tool-calls.md, section 2026 trace datasets (cites the vendor page)"


def norm(model):
    """Normalised id: lower case, no provider prefix, no `@provider` suffix, runs of other characters become `-`."""
    text = str(model or "").strip().lower().split("@")[0].split("/")[-1].split(":")[0]
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


MODEL_RELEASE = {}
ALIASES = {}


def _add(model, released, lab, source, *aliases):
    MODEL_RELEASE[norm(model)] = {"released": released, "lab": lab, "source": source}
    for alias in aliases:
        ALIASES[norm(alias)] = norm(model)


# Open-weight models: month of the Hub repository `createdAt`.
_add("Qwen3.8-27B", "2026-08", "alibaba", HF + "Qwen/Qwen3.8-27B")
_add("Qwen3.8-Flash-Next", "2026-08", "alibaba", HF + "Qwen/Qwen3.8-Flash-Next")
_add("Qwen3.6-27B", "2026-04", "alibaba", HF + "Qwen/Qwen3.6-27B")
_add("Qwen3.6-35B-A3B", "2026-04", "alibaba", HF + "Qwen/Qwen3.6-35B-A3B")
_add("Qwen3.5-397B-A17B", "2026-02", "alibaba", HF + "Qwen/Qwen3.5-397B-A17B")
_add("Qwen3.5-122B-A10B", "2026-02", "alibaba", HF + "Qwen/Qwen3.5-122B-A10B", "Qwen3.5-122B")
_add("DeepSeek-V4-Flash", "2026-04", "deepseek", HF + "deepseek-ai/DeepSeek-V4-Flash")
_add("DeepSeek-V4-Pro", "2026-04", "deepseek", HF + "deepseek-ai/DeepSeek-V4-Pro")
_add("DeepSeek-V4-Flash-0731", "2026-07", "deepseek", HF + "deepseek-ai/DeepSeek-V4-Flash-0731", "dsv4-flash-0731")
_add("DeepSeek-V3.2", "2025-12", "deepseek", HF + "deepseek-ai/DeepSeek-V3.2")
_add("MiniMax-M2.5", "2026-02", "minimax", HF + "MiniMaxAI/MiniMax-M2.5")
_add("MiniMax-M2.1", "2025-12", "minimax", HF + "MiniMaxAI/MiniMax-M2.1")
_add("GLM-5.1", "2026-04", "zhipu", HF + "zai-org/GLM-5.1", "GLM-5.1-FP8")
_add("GLM-5", "2026-02", "zhipu", HF + "zai-org/GLM-5")
_add("GLM-4.7", "2025-12", "zhipu", HF + "zai-org/GLM-4.7")
_add("Kimi-K2.5", "2026-01", "moonshot", HF + "moonshotai/Kimi-K2.5")
_add("Kimi-K2.6", "2026-04", "moonshot", HF + "moonshotai/Kimi-K2.6")
_add("MiMo-V2.5-Pro", "2026-04", "xiaomi", HF + "XiaomiMiMo/MiMo-V2.5-Pro", "mimo-v2.5-pro")
_add("Qwen3.5-35B-A3B", "2026-02", "alibaba", HF + "Qwen/Qwen3.5-35B-A3B")
_add("GLM-5.2", "2026-06", "zhipu", HF + "zai-org/GLM-5.2")
_add("MiniMax-M3", "2026-06", "minimax", HF + "MiniMaxAI/MiniMax-M3")
_add("Kimi-K3", "2026-06", "moonshot", HF + "moonshotai/Kimi-K3")
_add("gemma-4-31B-it", "2026-03", "google", HF + "google/gemma-4-31B-it")
_add("Laguna-M.1", "2026-06", "poolside", HF + "poolside/Laguna-M.1")

# Hosted models: the vendor announcement.
_add("claude-opus-4-8", "2026-05", "anthropic", "https://www.anthropic.com/news/claude-opus-4-8 (2026-05-28)")
_add("claude-opus-4-7", "2026-04", "anthropic", "https://www.anthropic.com/news/claude-opus-4-7 (2026-04-16)")
_add("claude-opus-4-6", "2026-02", "anthropic", NOTE + " (Claude Opus 4.6, 2026-02-05)")
_add("claude-sonnet-4-6", "2026-02", "anthropic", NOTE + " (Claude Sonnet 4.6, 2026-02-17)")
_add("gpt-5.5", "2026-04", "openai", "https://openai.com/index/introducing-gpt-5-5/ (2026-04-23)", "gpt-5.5-2026-04-23")
_add("claude-fable-5-1", "2026-09", "anthropic", "https://www.igeeksblog.com/anthropic-claude-fable-5-1/ (2026-09-01)")
_add("gpt-6-astra", "2026-09", "openai", "https://axios.com/2026/09/03/openai-astra-gpt-6-agi-brockman (2026-09-03)")
_add(
    "grok-4.6",
    "2026-08",
    "xai",
    "https://artificialanalysis.ai/models/comparisons/muse-spark-1-3-vs-grok-4-6 (2026-08-12)",
)
_add(
    "muse-spark-1.3",
    "2026-09",
    "meta",
    "https://axios.com/2026/09/02/meta-debuts-muse-spark-13-as-personal-agent-work-continues",
)
_add(
    "Qwen3.8-Max",
    "2026-08",
    "alibaba",
    "https://dev.to/czmilo/qwen-38-max-vs-glm-52-vs-kimi-k3-vs-deepseek-v4-flash-2026-the-complete-frontier-model-31db (2026-08-03)",
)
_add(
    "Qwen3.8-Flash",
    "2026-08",
    "alibaba",
    "https://www.datacamp.com/blog/glm-5-3-flash-vs-qwen3-8-flash-next (Qwen3.8 Flash, 2026-08)",
)
_add("GLM-5.3", "2026-08", "zhipu", HF + "zai-org/GLM-5.3")
_add("GLM-5.3-Flash", "2026-08", "zhipu", HF + "zai-org/GLM-5.3-Flash")
_add("DeepSeek-V4.1-Flash", "2026-09", "deepseek", HF + "deepseek-ai/DeepSeek-V4.1-Flash")
_add(
    "claude-opus-5-5",
    "2026-09",
    "anthropic",
    "https://techcrunch.com/2026/09/22/anthropic-releases-opus-5-5-with-lower-prices-and-fable-level-performance/ (2026-09-22)",
)
_add("gpt-6.1-sol", "2026-09", "openai", "https://openai.com/index/introducing-gpt-6-1-sol/ (2026-09-29)")
_add(
    "kimi-k3.1-pro",
    "2026-10",
    "moonshot",
    "https://opencode.ai/data/compare/moonshotai/kimi-k3-1-pro/openai/gpt-6-1-sol (2026-10-23)",
)
_add("claude-opus-5", "2026-07", "anthropic", "https://www.anthropic.com/news/claude-opus-5 (2026-07-24)")
_add(
    "claude-sonnet-5",
    "2026-06",
    "anthropic",
    "https://techcrunch.com/2026/06/30/anthropic-launches-claude-sonnet-5-as-a-cheaper-way-to-run-agents",
)
_add(
    "claude-fable-5",
    "2026-06",
    "anthropic",
    "https://www.macrumors.com/2026/06/09/anthropic-fable-5/ (2026-06-09)",
    "fable-5",
)
_add(
    "gpt-5.6-sol",
    "2026-06",
    "openai",
    "https://openai.com/index/previewing-gpt-5-6-sol/ (preview 2026-06-26, general 2026-07-09)",
)
_add(
    "gpt-5.6-terra",
    "2026-06",
    "openai",
    "https://openai.com/index/previewing-gpt-5-6-sol/ (preview 2026-06-26, general 2026-07-09)",
)
_add(
    "gpt-5.6-luna",
    "2026-06",
    "openai",
    "https://openai.com/index/previewing-gpt-5-6-sol/ (preview 2026-06-26, general 2026-07-09)",
)
_add("gpt-5.4", "2026-03", "openai", "model id date 2026-03-05 (gpt-5.4-2026-03-05)", "gpt-5.4-2026-03-05")
_add(
    "gpt-5.3-codex",
    "2026-02",
    "openai",
    "https://artificialanalysis.ai/models/comparisons/gemini-3-1-pro-preview-vs-gpt-5-3-codex (2026-02-05)",
)
_add(
    "grok-4.5",
    "2026-07",
    "xai",
    "https://techcrunch.com/2026/07/08/spacexai-releases-grok-4-5-which-elon-describes-as-an-opus-class-model/",
)
_add(
    "gemini-3.5-flash",
    "2026-05",
    "google",
    "https://docs.cloud.google.com/vertex-ai/generative-ai/docs/models/gemini/3-5-flash (2026-05-19)",
)
_add(
    "gemini-3.1-pro-preview",
    "2026-02",
    "google",
    "https://blog.google/innovation-and-ai/models-and-research/gemini-models/gemini-3-1-pro/ (2026-02-19)",
)
_add("composer-2.5", "2026-05", "cursor", "https://cursor.com/changelog/composer-2-5 (2026-05-18)")
_add(
    "claude-haiku-4-5-20251001", "2025-10", "anthropic", "model id date 20251001 (Claude Haiku 4.5)", "claude-haiku-4-5"
)
_add("claude-opus-4-5-20251101", "2025-11", "anthropic", "model id date 20251101 (Claude Opus 4.5)")
_add("claude-sonnet-4-5-20250929", "2025-09", "anthropic", "model id date 20250929 (Claude Sonnet 4.5)")
_add("claude-opus-4-1-20250805", "2025-08", "anthropic", "model id date 20250805 (Claude Opus 4.1)")


def canonical(model):
    """One id for every spelling of a model (`GLM-5.1` and `GLM-5.1-FP8` give the same id); used by the model cap."""
    key = norm(model)
    return ALIASES.get(key, key)


def release_of(model):
    key = norm(model)
    entry = MODEL_RELEASE.get(ALIASES.get(key, key))
    return entry["released"] if entry else None


def lab_of(model):
    key = norm(model)
    entry = MODEL_RELEASE.get(ALIASES.get(key, key))
    return entry["lab"] if entry else None


def status(model):
    """`ok` when the model was released in 2026 or later, `old` before 2026, `unknown` when it is not in the table."""
    released = release_of(model)
    if released is None:
        return "unknown"
    return "ok" if released >= "2026-01" else "old"
