"""Platform adapter registry. Order is the fingerprint ladder (most distinctive first)."""
from __future__ import annotations

from .base import Adapter
from .llamacpp import LlamaCpp
from .llamaswap import LlamaSwap
from .lmstudio import LmStudio
from .ollama import Ollama
from .others import (Jan, KoboldCpp, LiteLLM, LocalAI, OpenAICompat, OpenWebUI, SGLang, TabbyApi, TextGenWebUI,
                     Tgi)
from .strata import Strata
from .vllm import Vllm


def make_adapters() -> list[Adapter]:
    return [Ollama(), Strata(), LlamaCpp(), LlamaSwap(), Vllm(), SGLang(), Tgi(), LmStudio(), KoboldCpp(), TextGenWebUI(),
            OpenWebUI(), LiteLLM(), TabbyApi(), LocalAI(), Jan(), OpenAICompat()]


KINDS = [a.kind for a in make_adapters()]
