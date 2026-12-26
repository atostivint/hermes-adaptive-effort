"""Pure rubric-score -> effort mapping.

No I/O, no Hermes imports at module import time (core is imported lazily so the
unit tests run without a Hermes install). Rules:

* Scorers answer an ordered 3-level score rubric: 0 = low, 1 = medium, 2 = high,
  with deterministic thresholds <0.5, 0.5..<1.5, >=1.5.
* Anything outside 0..2, non-finite, or non-numeric is invalid -> ``None``.
* The target level is always clamped onto the route's own declared vocabulary
  (``agent.reasoning_effort.clamp_effort``): never an unsupported wire value.
"""

from __future__ import annotations

import math
from urllib.parse import urlsplit
from typing import Optional, Sequence

#: Normalized labels Hermes Adaptive Effort may select. Never a fourth value.
EFFORT_LABELS: tuple[str, ...] = ("low", "medium", "high")
CHOICE_LEVELS: tuple[str, ...] = ("minimal", "low", "medium", "high", "xhigh", "max")
#: The opt-in "no reasoning" level (issue #83). It stays outside ``CHOICE_LEVELS`` so no
#: implicit clamp, raise or score can ever reach it: it is offered to a scorer only when the
#: operator set ``allow_none`` and the exact route already declares it.
NONE_LEVEL = "none"
#: Ordering used only where ``none`` may take part (bounds, named choices, escalation).
EFFORT_ORDER: tuple[str, ...] = (NONE_LEVEL,) + CHOICE_LEVELS

#: Rubric boundaries (documented in README.md).
LOW_MAX = 0.5
MEDIUM_MAX = 1.5

# Exact Contributor Free slug; other Muse tiers can have different ceilings.
MUSE_CONTRIBUTOR_FREE = "muse-spark-1.3-contributor-free"
MUSE_CONTRIBUTOR_EFFORTS = ("minimal", "low", "medium", "high", "xhigh")
MUSE_STANDARD_13_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
MUSE_STANDARD_12_EFFORTS = ("minimal", "low", "medium", "high", "xhigh")
MUSE_INJECTION_EFFORTS = {
    "muse-spark-1.3": MUSE_STANDARD_13_EFFORTS,
    "muse-spark-1.2": MUSE_STANDARD_12_EFFORTS,
    "muse-spark-1.3-contributor-free": MUSE_CONTRIBUTOR_EFFORTS,
    "muse-spark-1.3-contributor": MUSE_CONTRIBUTOR_EFFORTS,
    "muse-spark-1.2-contributor": MUSE_CONTRIBUTOR_EFFORTS,
}

# Deliberately explicit Go route evidence. Each entry binds an exact model to
# the field/container and wire vocabulary published for that route; generic
# OpenAI-compatible fallback support is never sufficient to add a field.
OPEN_CODE_GO_INJECTION_ROUTES = {
    "codex_responses": {
        "gpt-6-luna": ("reasoning", ("low", "medium", "high", "xhigh")),
        "gpt-5.6-luna": ("reasoning", ("low", "medium", "high", "xhigh", "max")),
        "grok-4.7": ("reasoning", ("low", "medium", "high", "xhigh")),
        "grok-4.6": ("reasoning", ("low", "medium", "high", "xhigh")),
        "grok-4.5": ("reasoning", ("low", "medium", "high")),
        **{model: ("reasoning", values) for model, values in MUSE_INJECTION_EFFORTS.items()
           if model.endswith("-contributor")},
    },
    "chat_completions": {
        "glm-5.2": ("reasoning_effort", ("high", "max")),
        "glm-5.3": ("paired_effort", ("low", "high", "max")),
        # Go accepted these levels on 2026-11-11 (one 200 per level): acceptance only,
        # it does not prove the level changes reasoning intensity.
        "glm-5.3-flash": ("reasoning_effort", ("low", "high", "max")),
        "kimi-k3": ("reasoning_effort", ("low", "high", "max")),
        # Exact Go Chat route: live calls accepted all three values. Xiaomi does
        # not currently promise distinct reasoning intensity among them.
        "mimo-v2.6-flash": ("reasoning_effort", ("low", "medium", "high")),
        "deepseek-v4-pro": ("paired_effort", ("low", "high", "max")),
        "deepseek-v4-flash": ("paired_effort", ("low", "high", "max")),
        "deepseek-v4.1-flash": ("paired_effort", ("low", "medium", "high", "max")),
        # Measured 2026-11-11: Go answered 200 to each listed level, once. Acceptance
        # (the value was taken) is not evidence of a distinct reasoning intensity.
        "minimax-m3.1-flash": ("reasoning_effort", ("low", "medium", "high", "xhigh", "max")),
        "step-5-preview": ("reasoning_effort", ("low", "medium", "high")),
        # Measured 2026-11-16 on zen/go/v1; acceptance only, intensity unmeasured.
        "hy4-flash-free": ("reasoning_effort", ("minimal", "low", "medium", "high", "xhigh",
                                                "max")),
        # Measured 2026-11-16 on zen/go/v1; acceptance only, intensity unmeasured.
        # ``minimal`` was not probed for this id and is not inferred.
        "qwen4-max": ("reasoning_effort", ("low", "medium", "high", "xhigh", "max")),
        # Measured 2026-11-16 on zen/go/v1; acceptance only, intensity unmeasured.
        # ``minimal`` was not probed for this id and is not inferred.
        "kimi-k2.7-code": ("reasoning_effort", ("low", "medium", "high", "xhigh", "max")),
        # Measured 2026-11-16 on zen/go/v1; acceptance only, intensity unmeasured.
        # ``minimal`` was not probed for this id and is not inferred.
        "longcat-2.0": ("reasoning_effort", ("low", "medium", "high", "xhigh", "max")),
        # Measured 2026-11-16 on zen/go/v1; acceptance only, intensity unmeasured. The gateway
        # refused ``max`` and named low/medium/high/xhigh as the supported set, so xhigh is the
        # ceiling; ``minimal`` was not probed and is not inferred.
        "iceman-contributor-free": ("reasoning_effort", ("low", "medium", "high", "xhigh")),
    },
}
_OPEN_CODE_GO_PROVIDERS = frozenset({"opencode-go", "opencode_go", "go", "opencode-go-sub"})

# Exact OpenAI Codex Responses routes allowed to use native named-choice classification.
# The vocabulary itself always comes from the host's own per-model table
# (``agent.reasoning_effort.codex_supported_efforts``): a hand-written list would drift from
# the ladder Hermes actually sends, and the host already knows that ``none`` 400s on the
# ``gpt-6.1-sol`` ladder while the GPT-5.6 one lists it. Only these twenty-one IDs are
# registered; ``gpt-6.1-terra-900k`` does not exist, Daybreak stays out, and no neighbouring
# or suffixed ID is ever inferred. Naming a vocabulary says nothing about cache behaviour:
# only ``gpt-6.1-sol`` is a dynamic route by default, the other twenty keep one retained
# decision unless the operator lists them in ``adaptive_effort_routes`` (issue #173/#249
# adds the six GPT-6.2/GPT-6.3 IDs: ``gpt-6.2-sol``, ``gpt-6.2-sol-900k``,
# ``gpt-6.2-astra``, ``gpt-6.2-astra-900k``, ``gpt-6.3-astra``, ``gpt-6.3-astra-900k``).
CODEX_PROVIDER = "openai-codex"
CODEX_CHOICE_MODELS = frozenset({
    "gpt-6.1-sol", "gpt-6.1-sol-900k",
    "gpt-6-astra", "gpt-6-astra-900k",
    "gpt-6.1-terra",
    "gpt-6.2-sol", "gpt-6.2-sol-900k",
    "gpt-6.2-astra", "gpt-6.2-astra-900k",
    "gpt-6.3-astra", "gpt-6.3-astra-900k",
    "gpt-6-sol", "gpt-6-sol-900k",
    "gpt-6-luna", "gpt-6-luna-900k",
    "gpt-5.6-sol", "gpt-5.6-sol-900k",
    "gpt-5.6-terra", "gpt-5.6-terra-900k",
    "gpt-5.6-luna", "gpt-5.6-luna-900k",
})

#: Exact CommandCode Chat Completions route. DeepSeek documents ``low``/``high``/``max`` and
#: maps ``medium`` to ``high``, so ``medium`` is not offered as a choice; the shared
#: ``medium -> high`` vocabulary override stays the only path to it. The carrier is the
#: existing top-level ``reasoning_effort``: no field is ever injected here, no thinking
#: toggle is touched, and the model is matched whole (a bare slug is a different id).
COMMANDCODE_PROVIDER = "commandcode"
COMMANDCODE_CHOICE_ROUTES = {
    "deepseek/deepseek-v4.1-flash": ("low", "high", "max"),
}

# Exact Anthropic API model registry. Profiles are documentation only; this
# table is the plugin's explicit assertion that the native Messages route can
# carry output_config.effort for these exact model ids.
ANTHROPIC_EFFORT_ROUTES = {
    "claude-fable-5-1": ("low", "medium", "high", "xhigh", "max"),
    "claude-mythos-5-1": ("low", "medium", "high", "xhigh", "max"),
    "claude-opus-5-5": ("low", "medium", "high", "xhigh", "max"),
    "claude-opus-5": ("low", "medium", "high", "xhigh", "max"),
    "claude-sonnet-5-5": ("low", "medium", "high", "xhigh", "max"),
    "claude-fable-5": ("low", "medium", "high", "xhigh", "max"),
    "claude-mythos-5": ("low", "medium", "high", "xhigh", "max"),
    "claude-opus-4-8": ("low", "medium", "high", "xhigh", "max"),
    "claude-opus-4-7": ("low", "medium", "high", "xhigh", "max"),
    "claude-opus-4-6": ("low", "medium", "high", "max"),
    "claude-sonnet-5": ("low", "medium", "high", "xhigh", "max"),
    "claude-sonnet-4-6": ("low", "medium", "high", "max"),
}

#: Exact Claude Code DirectSDK routes (``chat_completions`` through the experimental
#: subscription adapter). The adapter maps the existing ``extra_body.reasoning.effort`` to
#: ``output_config.effort`` / ``--effort``. Claude Code 2.1.308 accepted all five levels for
#: the ``[1m]`` variants on 2026-10-29 (acceptance, not proof each level was independently
#: applied; not an end-to-end DirectSDK test). Fable 5.1, Opus 5 (observed fallbacks), Haiku 4.5
#: (effort unsupported) and Daybreak are deliberately absent; ids are never inferred from the
#: ``claude-*`` family and the ``[1m]`` suffix is never stripped. Naming a vocabulary says nothing
#: about cache behaviour: these routes are never dynamic and never trialled.
DIRECTSDK_PROVIDER = "claude-subscription-directsdk-experimental"
_DIRECTSDK_LEVELS = ("low", "medium", "high", "xhigh", "max")
_DIRECTSDK_BASE_MODELS = (
    "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-4-8",
    "claude-sonnet-5",
)
DIRECTSDK_CHOICE_ROUTES = {
    model_id: _DIRECTSDK_LEVELS
    for base in _DIRECTSDK_BASE_MODELS for model_id in (base, base + "[1m]")
}

ANTHROPIC_PER_MESSAGE_MODELS = frozenset({
    "claude-fable-5-1", "claude-mythos-5-1", "claude-opus-5-5",
    "claude-opus-5", "claude-sonnet-5-5",
})

#: Exact OpenRouter Chat Completions routes with a documented named vocabulary.
#: The Claude entries use the top-level ``verbosity`` control (answer effort for
#: Anthropic models); Argon uses the existing ``extra_body.reasoning.effort``.
OPENROUTER_CLAUDE_VERBOSITY_ROUTES = {
    "anthropic/claude-opus-5.5": ("low", "medium", "high", "xhigh", "max"),
    "anthropic/claude-sonnet-5.5": ("low", "medium", "high", "xhigh", "max"),
    "anthropic/claude-haiku-5.5": ("low", "medium", "high", "xhigh", "max"),
    "anthropic/claude-fable-5.1": ("low", "medium", "high", "xhigh", "max"),
    "anthropic/claude-opus-5": ("low", "medium", "high", "xhigh", "max"),
    "anthropic/claude-sonnet-5": ("low", "medium", "high", "xhigh", "max"),
    "anthropic/claude-fable-5": ("low", "medium", "high", "xhigh", "max"),
}
OPENROUTER_CHOICE_ROUTES = {
    **OPENROUTER_CLAUDE_VERBOSITY_ROUTES,
    "google/gemini-4-argon": ("low", "medium", "high"),
}

#: Exact native Gemini routes (``generativelanguage.googleapis.com``, Chat Completions
#: transport) whose carrier is ``extra_body.thinking_config.thinkingLevel``. Native raw
#: ``minimal``/``xhigh`` returned HTTP 400 on 2026-10-29, so they are not in the vocabulary.
#: The 2026-11-01 probe accepted low/medium/high for the Gemini 3 Flash and Flash-Lite
#: IDs; Gemini 3 Pro stays at low/high, matching Hermes' own Pro mapping.
GEMINI_NATIVE_PROVIDERS = frozenset({"gemini", "google", "google-gemini", "google-ai-studio"})
GEMINI_NATIVE_THINKING_ROUTES = {
    "gemini-4-argon": ("low", "medium", "high"),
    "gemini-3.8-flash": ("low", "medium", "high"),
    "gemini-3.6-flash": ("low", "medium", "high"),
    "gemini-3.5-flash-lite": ("low", "medium", "high"),
    "gemini-3.1-flash-lite": ("low", "medium", "high"),
    "gemini-3-flash-preview": ("low", "medium", "high"),
    "gemini-3.1-pro-preview": ("low", "high"),
}


def score_to_label(score) -> Optional[str]:
    """Rubric score -> normalized label; ``None`` for anything invalid."""
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return None
    value = float(score)
    if not math.isfinite(value) or not 0.0 <= value <= 2.0:
        return None
    if value < LOW_MAX:
        return "low"
    if value < MEDIUM_MAX:
        return "medium"
    return "high"


#: Memo of the static registry lookups below. Only a lookup that really finished is stored: a
#: failed lazy ``agent.*`` import is never cached, because Hermes may be importable later.
_CACHE_LIMIT = 512
_WIRE_CACHE: dict = {}
_CHOICE_CACHE: dict = {}
_DECLARED_CACHE: dict = {}


def clear_caches() -> None:
    """Drop the memoised route lookups (``reset_state`` and tests)."""
    _WIRE_CACHE.clear()
    _CHOICE_CACHE.clear()
    _DECLARED_CACHE.clear()


def _memo(cache: dict, key: tuple, compute):
    """``compute()`` returns ``(value, cacheable)``; only a cacheable value is remembered."""
    try:
        return cache[key]
    except KeyError:
        pass
    except TypeError:  # unhashable argument: no memo, same answer
        return compute()[0]
    value, cacheable = compute()
    if cacheable:
        if len(cache) >= _CACHE_LIMIT:
            cache.clear()
        cache[key] = value
    return value


def wire_efforts(provider: Optional[str], model: Optional[str]) -> tuple[str, ...]:
    """Wire vocabulary the (provider, model) route *really* accepts, when it is narrow.

    ``route_supported_efforts`` is Hermes' **entry** clamp: for every route that is
    not Codex it returns the widest OpenAI-compatible vocabulary, on the assumption
    that the transport clamps again downstream. A plugin hooked into
    ``llm_request`` runs **after** that transport clamp, so writing a level the wide
    set allows but the vendor rejects makes the request fail (Moonshot K3 and Ox
    Alpha reject ``medium``; GLM-5.2 rejects ``low`` and ``medium``). Returns ``()``
    when the route has no narrower declared set — the caller then falls back to
    Hermes' route data.
    """
    return _memo(_WIRE_CACHE, (provider, model), lambda: _wire_efforts(provider, model))


def _wire_efforts(provider: Optional[str], model: Optional[str]) -> tuple[tuple[str, ...], bool]:
    """``(vocabulary, cacheable)``; not cacheable when the Hermes core could not be read."""
    bare = (model or "").strip().lower().rsplit("/", 1)[-1]
    if not bare:
        return (), True
    if bare in MUSE_INJECTION_EFFORTS:
        return MUSE_INJECTION_EFFORTS[bare], True
    if (provider or "").strip().lower() in _OPEN_CODE_GO_PROVIDERS:
        for route in OPEN_CODE_GO_INJECTION_ROUTES.values():
            declared = route.get(bare)
            if declared:
                return declared[1], True
    try:
        from agent import reasoning_effort as _core
    except Exception:
        return (), False
    try:
        if "kimi" in bare or "moonshot" in bare or _core._KIMI_K3_SLUG_RE.search(bare):
            # K3 = low/high/max, K2-era = low/medium/high (host-side detection reused).
            return tuple(_core.kimi_supported_efforts(bare)), True
        for prefix, attribute in (("glm-5.2", "GLM52_EFFORTS"), ("glm-5.3", "GLM53_EFFORTS")):
            if bare.startswith(prefix):
                return tuple(getattr(_core, attribute)), True
    except Exception:
        return (), False
    return (), True


def wire_overrides(vocabulary: Sequence[str]) -> Optional[dict]:
    """Declared vendor re-mapping for a level the vendor spells differently.

    Kimi K3's positional middle is ``high`` (the server default), so ``medium``
    must round **up** to ``high`` rather than down to ``low``; without this the
    clamp would silently halve the requested effort.
    """
    try:
        from agent import reasoning_effort as _core
    except Exception:
        return None
    try:
        if tuple(vocabulary) == tuple(_core.KIMI_K3_EFFORTS):
            return dict(_core.KIMI_K3_OVERRIDES)
        if tuple(vocabulary) == tuple(_core.GLM52_EFFORTS):
            return dict(_core.GLM52_OVERRIDES)
        if tuple(vocabulary) == tuple(_core.GLM53_EFFORTS):
            return dict(_core.GLM53_OVERRIDES)
        if tuple(vocabulary) == ("low", "high", "max"):
            # Several exact vendor APIs omit a literal medium tier and document
            # it as the next tier up; preserve that declared semantic mapping.
            return {"medium": "high", "xhigh": "max"}
    except Exception:
        return None
    return None


def supported_efforts(provider: Optional[str], model: Optional[str],
                      supported: Optional[Sequence[str]] = None) -> tuple[str, ...]:
    """Levels the route accepts, from Hermes' own route vocabulary table.

    ``supported`` overrides the lookup (used by tests and by callers that already
    read the provider profile). A route with a narrower *wire* vocabulary than the
    OpenAI-compatible default wins over the default. Unknown/undeclared routes fall
    back to the widest OpenAI-compatible vocabulary — the same default
    ``clamp_effort`` applies.
    """
    if supported:
        return tuple(str(level) for level in supported)
    try:
        from agent.reasoning_effort import route_supported_efforts
    except Exception:
        return ()
    try:
        if (provider or "").strip().lower() != "openai-codex":
            narrow = wire_efforts(provider, model)
            if narrow:
                return narrow
        return tuple(route_supported_efforts(provider, model))
    except Exception:
        return ()


def route_choice_levels(provider: Optional[str], model: Optional[str], api_mode: Optional[str],
                        base_url: Optional[str] = None) -> tuple[str, ...]:
    """Exact route vocabularies allowed to use native named-choice classification.

    This intentionally does not use Hermes' generic OpenAI-compatible fallback
    or model-profile documentation as route evidence.
    """
    return _memo(_CHOICE_CACHE, (provider, model, api_mode, base_url),
                 lambda: _route_choice_levels(provider, model, api_mode, base_url))


def _route_choice_levels(provider: Optional[str], model: Optional[str], api_mode: Optional[str],
                         base_url: Optional[str]) -> tuple[tuple[str, ...], bool]:
    """Automatic named choices for the exact route, filtered out of its declared levels."""
    levels, cacheable = _route_declared_levels(provider, model, api_mode, base_url)
    return tuple(level for level in levels if level in CHOICE_LEVELS), cacheable


def route_declares_none(provider: Optional[str], model: Optional[str], api_mode: Optional[str],
                        base_url: Optional[str] = None) -> bool:
    """Does this exact registered route's own vocabulary already list ``none``?

    True only for a route the registry binds to an exact provider/model/API pair whose
    declared levels include ``none``. Hermes' generic OpenAI-compatible entry vocabulary
    does list ``none``, but that is never evidence for a specific vendor route; it is only
    the widest default, and this plugin treats unverified support as absent.
    """
    declared = _memo(_DECLARED_CACHE, (provider, model, api_mode, base_url),
                     lambda: _route_declared_levels(provider, model, api_mode, base_url))
    return NONE_LEVEL in declared


def _route_declared_levels(provider: Optional[str], model: Optional[str],
                           api_mode: Optional[str],
                           base_url: Optional[str]) -> tuple[tuple[str, ...], bool]:
    """``(levels, cacheable)`` for the exact registry, *unfiltered* (may include ``none``)."""
    cacheable = True
    provider_name = (provider or "").strip().lower()
    api = (api_mode or "").strip().lower()
    model_id = (model or "").strip().lower()
    bare = model_id.rsplit("/", 1)[-1]
    openrouter_model = _openrouter_model_id(model_id)
    levels: Sequence[str] = ()
    if provider_name in _OPEN_CODE_GO_PROVIDERS:
        declared = OPEN_CODE_GO_INJECTION_ROUTES.get(api, {}).get(bare)
        if declared:
            levels = declared[1]
    elif provider_name in {"opencode", "opencode-zen", "opencode_zen", "zen"} \
            and api == "codex_responses":
        levels = MUSE_INJECTION_EFFORTS.get(bare, ())
    elif (provider_name == CODEX_PROVIDER and api == "codex_responses"
          and bare in CODEX_CHOICE_MODELS):
        try:
            from agent.reasoning_effort import codex_supported_efforts
            levels = codex_supported_efforts(model_id)
        except Exception:
            levels = ()
            cacheable = False
    elif (provider_name == COMMANDCODE_PROVIDER and api == "chat_completions"
          and model_id in COMMANDCODE_CHOICE_ROUTES):
        levels = COMMANDCODE_CHOICE_ROUTES[model_id]
    elif directsdk_choice_route(provider_name, model_id, api):
        levels = DIRECTSDK_CHOICE_ROUTES[model_id]
    elif (provider_name == "anthropic" and api == "anthropic_messages"
          and _native_anthropic_host(base_url)):
        levels = ANTHROPIC_EFFORT_ROUTES.get(bare, ())
    elif (provider_name == "openrouter" and api == "chat_completions"
          and _openrouter_host(base_url)):
        levels = OPENROUTER_CHOICE_ROUTES.get(openrouter_model, ())
    elif (native_gemini_thinking_route(provider_name, model_id, api, base_url)
          or gemini_openai_thinking_route(provider_name, model_id, api, base_url)):
        levels = GEMINI_NATIVE_THINKING_ROUTES.get(_gemini_model_id(model_id), ())
    normalized = tuple(
        str(level).strip().lower() for level in levels
        if isinstance(level, str) and level.strip())
    return normalized, cacheable


def directsdk_choice_route(provider: Optional[str], model: Optional[str],
                           api_mode: Optional[str]) -> bool:
    """Is this an exact DirectSDK route with a registered named vocabulary?

    The provider name plus the exact model string and API mode is the gate (no host exists
    to check); the model is compared whole, so a prefix or a stripped ``[1m]`` never matches.
    """
    return (
        (provider or "").strip().lower() == DIRECTSDK_PROVIDER
        and (api_mode or "").strip().lower() == "chat_completions"
        and (model or "").strip().lower() in DIRECTSDK_CHOICE_ROUTES
    )


def openrouter_verbosity_route(provider: Optional[str], model: Optional[str],
                               api_mode: Optional[str],
                               base_url: Optional[str]) -> bool:
    """Is this the exact OpenRouter Claude route whose carrier is ``verbosity``?"""
    return (
        (provider or "").strip().lower() == "openrouter"
        and (api_mode or "").strip().lower() == "chat_completions"
        and _openrouter_model_id((model or "").strip().lower())
        in OPENROUTER_CLAUDE_VERBOSITY_ROUTES
        and _openrouter_host(base_url)
    )


def openrouter_choice_route(provider: Optional[str], model: Optional[str],
                            api_mode: Optional[str],
                            base_url: Optional[str]) -> bool:
    """Is this an exact OpenRouter route with a registered named vocabulary?"""
    return (
        (provider or "").strip().lower() == "openrouter"
        and (api_mode or "").strip().lower() == "chat_completions"
        and _openrouter_model_id((model or "").strip().lower()) in OPENROUTER_CHOICE_ROUTES
        and _openrouter_host(base_url)
    )


def native_gemini_thinking_route(provider: Optional[str], model: Optional[str],
                                 api_mode: Optional[str], base_url: Optional[str]) -> bool:
    """Is this an exact native Gemini route with a registered ``thinkingLevel`` vocabulary?"""
    return (
        (provider or "").strip().lower() in GEMINI_NATIVE_PROVIDERS
        and (api_mode or "").strip().lower() == "chat_completions"
        and _gemini_model_id((model or "").strip().lower()) in GEMINI_NATIVE_THINKING_ROUTES
        and native_gemini_host(base_url)
    )


def _gemini_model_id(model_id: str) -> str:
    for prefix in ("google/", "gemini/"):
        if model_id.startswith(prefix):
            return model_id[len(prefix):]
    return model_id


def _gemini_https_host(base_url: Optional[str]) -> Optional[str]:
    """Lower-cased path of an HTTPS ``generativelanguage.googleapis.com`` base, else ``None``."""
    try:
        parsed = urlsplit(str(base_url or ""))
        if (
            parsed.scheme.lower() == "https"
            and (parsed.hostname or "").lower() == "generativelanguage.googleapis.com"
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
        ):
            return parsed.path.rstrip("/").lower()
    except (TypeError, ValueError):
        pass
    return None


def native_gemini_host(base_url: Optional[str]) -> bool:
    """HTTPS ``generativelanguage.googleapis.com``, not the separate ``/openai`` surface."""
    path = _gemini_https_host(base_url)
    return path is not None and not path.endswith("/openai")


def gemini_openai_host(base_url: Optional[str]) -> bool:
    """HTTPS ``generativelanguage.googleapis.com`` OpenAI-compatible base (path ends ``/openai``)."""
    path = _gemini_https_host(base_url)
    return path is not None and path.endswith("/openai")


def gemini_openai_thinking_route(provider: Optional[str], model: Optional[str],
                                 api_mode: Optional[str], base_url: Optional[str]) -> bool:
    """Exact OpenAI-compatible Gemini route whose carrier is ``extra_body.google.thinking_config``."""
    return (
        (provider or "").strip().lower() in GEMINI_NATIVE_PROVIDERS
        and (api_mode or "").strip().lower() == "chat_completions"
        and _gemini_model_id((model or "").strip().lower()) in GEMINI_NATIVE_THINKING_ROUTES
        and gemini_openai_host(base_url)
    )


def _openrouter_model_id(model_id: str) -> str:
    prefix = "openrouter/"
    return model_id[len(prefix):] if model_id.startswith(prefix) else model_id


def _openrouter_host(base_url: Optional[str]) -> bool:
    try:
        parsed = urlsplit(str(base_url or ""))
        return (
            parsed.scheme.lower() == "https"
            and (parsed.hostname or "").lower() == "openrouter.ai"
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
        )
    except (TypeError, ValueError):
        return False


def _native_anthropic_host(base_url: Optional[str]) -> bool:
    try:
        parsed = urlsplit(str(base_url or ""))
        return (
            parsed.scheme.lower() == "https"
            and (parsed.hostname or "").lower() == "api.anthropic.com"
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
        )
    except (TypeError, ValueError):
        return False


def map_effort(label: Optional[str], provider: Optional[str] = None,
               model: Optional[str] = None,
               supported: Optional[Sequence[str]] = None) -> Optional[str]:
    """Normalized label -> a wire-legal effort, or ``None`` when it cannot be mapped."""
    if not isinstance(label, str):
        return None
    level = label.strip().lower()
    if level not in CHOICE_LEVELS and level != NONE_LEVEL:
        return None
    vocabulary = supported_efforts(provider, model, supported)
    if not vocabulary:
        return None
    if level == NONE_LEVEL and NONE_LEVEL not in {
            str(item).strip().lower() for item in vocabulary if isinstance(item, str)}:
        # ``none`` is only ever sent to a route that declares it; the vendor's own
        # "least effort" level is not a substitute (that would change reasoning intensity).
        return None
    try:
        from agent.reasoning_effort import clamp_effort
    except Exception:
        return None
    try:
        clamped = clamp_effort(level, vocabulary, wire_overrides(vocabulary))
    except Exception:
        return None
    if not isinstance(clamped, str) or clamped.strip().lower() not in vocabulary:
        return None
    return clamped.strip().lower()


def map_named_choice(label: Optional[str], supported: Sequence[str]) -> Optional[str]:
    """Re-clamp a named choice after a route change without escalating to ``max``.

    The exact choice returned for its original route is already valid. When that
    decision crosses to another named-choice route, retain the existing explicit
    ``medium -> high`` vendor mapping, but do not reinterpret ``xhigh`` as the new
    route's maximum tier.
    """
    if not isinstance(label, str):
        return None
    level = label.strip().lower()
    vocabulary = tuple(
        str(item).strip().lower() for item in supported
        if isinstance(item, str) and str(item).strip().lower() in EFFORT_ORDER)
    if level not in EFFORT_ORDER or not vocabulary:
        return None
    if level == NONE_LEVEL and level not in vocabulary:
        # ``none`` is never re-clamped onto a route that does not list it.
        return None
    try:
        from agent.reasoning_effort import clamp_effort
    except Exception:
        return None
    overrides = wire_overrides(vocabulary) or {}
    overrides = {key: value for key, value in overrides.items() if key != "xhigh"}
    try:
        clamped = clamp_effort(level, vocabulary, overrides)
    except Exception:
        return None
    if not isinstance(clamped, str) or clamped.strip().lower() not in vocabulary:
        return None
    return clamped.strip().lower()


def normalize_bound(value) -> Optional[str]:
    """Operator bound (``effort_floor`` / ``effort_ceiling``) -> a named level, or ``None``.

    ``None`` means "no bound": an empty value, the explicit switch-off words ``off`` / ``none``,
    and anything that is not a named level (so ``ultra`` and typos are ignored, fail-open).
    """
    if not isinstance(value, str):
        return None
    level = value.strip().lower()
    return level if level in CHOICE_LEVELS else None


def normalize_bounds(floor, ceiling) -> tuple[Optional[str], Optional[str]]:
    """``(floor, ceiling)`` after validation; a floor above the ceiling invalidates both."""
    low, high = normalize_bound(floor), normalize_bound(ceiling)
    if low and high and CHOICE_LEVELS.index(low) > CHOICE_LEVELS.index(high):
        return None, None
    return low, high


def bound_label(label: Optional[str], floor: Optional[str], ceiling: Optional[str]) -> Optional[str]:
    """Clamp a scorer label into ``[floor, ceiling]``; unbounded or unknown labels pass through.

    ``none`` takes part here as the level below ``minimal``, so an operator floor still
    lifts it (a floor of ``low`` means ``low``, and a ceiling never lifts it).
    """
    if not isinstance(label, str):
        return label
    level = label.strip().lower()
    if level not in EFFORT_ORDER:
        return label
    index = EFFORT_ORDER.index(level)
    if floor in CHOICE_LEVELS:
        index = max(index, EFFORT_ORDER.index(floor))
    if ceiling in CHOICE_LEVELS:
        index = min(index, EFFORT_ORDER.index(ceiling))
    return EFFORT_ORDER[index]


def raise_choice_level(current: Optional[str], supported: Sequence[str],
                       steps: int = 1) -> Optional[str]:
    """Move *current* up *steps* levels within a route's own list; never down.

    ``none`` counts as the level below ``minimal`` only when the route lists it, so a
    repeated tool error raises it by one step instead of leaving reasoning disabled.
    ``ultra`` is never in the ladder and is never reached.
    """
    if not isinstance(current, str):
        return current
    offered = {str(item).strip().lower() for item in supported if isinstance(item, str)}
    levels = [level for level in EFFORT_ORDER if level in offered]
    if current not in levels or steps < 1:
        return current
    return levels[min(levels.index(current) + int(steps), len(levels) - 1)]


def is_manual_change(incoming: object, seen: object, applied: object) -> bool:
    """Did the user change the effort by hand between two requests of one conversation?

    Hermes rebuilds the effort from its own state on every request, so a plugin rewrite
    never comes back as the next incoming value. An incoming value that differs from both
    the last one read (*seen*) and the last one the plugin wrote (*applied*, which a
    Desktop selector sync may echo back) was therefore set by the user. A manual choice
    that equals either remembered value cannot be told apart. Values only, no I/O.
    """
    def norm(value: object) -> str:
        return value.strip().lower() if isinstance(value, str) else ""

    current = norm(incoming)
    if not current or not norm(seen):
        return False
    return current not in (norm(seen), norm(applied))
