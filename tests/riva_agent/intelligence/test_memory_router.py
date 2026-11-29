from unittest.mock import MagicMock

import pytest

from riva_agent.intelligence.memory_router import AgentMemoryEvent, MemoryRouter


@pytest.fixture(scope="module")
def router():
    return MemoryRouter()


@pytest.mark.parametrize(
    "query, expected_extract, expected_explicit",
    [
        # Explicit Directives
        ("Remember that my favorite color is blue", True, True),
        ("Please keep in mind that I am allergic to nuts", True, True),
        ("Forget my old home address", True, True),
        # Durable Profile Facts
        ("I work as a software engineer at Google", True, False),
        ("My daughter goes to elementary school", True, False),
        ("I live in New York City", True, False),
        ("I have a peanut allergy", True, False),
        ("I prefer Python over JavaScript for backend work", True, False),
        # Transient Noise (Should be False)
        ("I had a sandwich for lunch", False, False),
        ("I am feeling a bit tired today", False, False),
        ("I'm just heading to the gym", False, False),
        ("I have a mild headache right now", False, False),
        # General Bypasses / Questions
        ("What is the capital of France?", False, False),
        ("How do I implement a binary search in Python?", False, False),
        ("Hi, how are you doing today?", False, False),
        ("Can you tell me a joke?", False, False),
        ("Elon Musk is the CEO of Tesla", False, False),
        # Goals/plans: recency-window material, not durable profile facts
        ("I'm starting gym from tmr", False, False),
        ("I'm thinking circuit for TMR like all the available machines", False, False),
        # Synthetic Protocol Envelopes
        ("OpenClaw runtime context for the immediately preceding user message.", False, False),
        ("<<<BEGIN_OPENCLAW_INTERNAL_CONTEXT>>>\n{}", False, False),
        ("This context is runtime-generated, not user-authored. Keep private.", False, False),
        # Edge Cases
        ("", False, False),
        ("   ", False, False),
    ],
)
def test_memory_router_logic(router, query, expected_extract, expected_explicit):
    event = router.route(query)
    assert isinstance(event, AgentMemoryEvent)
    assert event.should_extract_memory == expected_extract
    assert event.is_explicit == expected_explicit


def test_latency_is_recorded(router):
    event = router.route("I work at Google")
    assert event.latency_ms >= 0


def test_memory_router_helpers():
    from riva_agent.intelligence.memory_router import get_memory_router, route_memory

    router = get_memory_router()
    assert isinstance(router, MemoryRouter)

    event = route_memory("Remember to buy milk")
    assert isinstance(event, AgentMemoryEvent)
    assert event.is_explicit is True
    assert event.should_extract_memory is True


def test_memory_router_config_integration(monkeypatch):
    from unittest.mock import MagicMock, patch

    from riva_agent import config
    from riva_agent.intelligence.memory_router import MemoryRouter, get_memory_router

    # 1. By default, enable_laya reflects config.MEMORY_ROUTER_LAYA_ENABLED
    monkeypatch.setattr(config, "MEMORY_ROUTER_LAYA_ENABLED", False)
    r_default = MemoryRouter()
    assert r_default.enable_laya is False
    assert r_default.agent is None

    # 2. Explicit enable_laya parameter overrides config
    with patch.dict("sys.modules", {"laya_mlx": MagicMock()}):
        r_explicit_true = MemoryRouter(enable_laya=True)
        assert r_explicit_true.enable_laya is True

    r_explicit_false = MemoryRouter(enable_laya=False)
    assert r_explicit_false.enable_laya is False

    # 3. get_memory_router dynamically responds to config or explicit parameter
    monkeypatch.setattr(config, "MEMORY_ROUTER_LAYA_ENABLED", False)
    r1 = get_memory_router()
    assert r1.enable_laya is False

    with patch.dict("sys.modules", {"laya_mlx": MagicMock()}):
        r2 = get_memory_router(enable_laya=True)
        assert r2.enable_laya is True

    r3 = get_memory_router(enable_laya=False)
    assert r3.enable_laya is False

    # 4. Verify Laya inference is invoked when agent is present
    mock_agent = MagicMock()
    mock_agent.predict.return_value = {
        "answers": {
            "memory_category": {
                "choice": "durable_profile",
                "probabilities": {"durable_profile": 0.9, "momentary_state": 0.1},
            }
        }
    }
    r_laya = MemoryRouter(enable_laya=False)
    r_laya.agent = mock_agent

    event = r_laya.route("I live in Munich")
    assert event.should_extract_memory is True
    assert mock_agent.predict.called


def _laya_router(choice: str, p_durable: float, p_momentary: float) -> MemoryRouter:
    """Build a router with a stubbed Laya agent returning the given verdict."""
    router = MemoryRouter(enable_laya=False)
    router.agent = MagicMock()
    router.agent.predict.return_value = {
        "answers": {
            "memory_category": {
                "choice": choice,
                "probabilities": {"durable_profile": p_durable, "momentary_state": p_momentary},
            }
        }
    }
    return router


def test_hybrid_gate_regex_rescues_laya_rejection():
    """A durable-regex hit admits a fact even when Laya's softened scores say momentary.

    Regression: under the production Laya config, 'I prefer X' phrasings scored
    ~0.46 durable (binary calibration temperature ~1.9 compresses confidence
    toward 0.5) and were rejected by the old winner-take-all gate, so no
    candidate was ever staged for them.
    """
    router = _laya_router("momentary_state", p_durable=0.46, p_momentary=0.54)
    event = router.route("I prefer circuit training over free weights")
    assert event.should_extract_memory is True


def test_hybrid_gate_laya_durable_without_threshold_passes():
    """Laya's own durable verdict needs only a positive margin, not 0.55+.

    Regression: clear identity facts scored ~0.64-0.76 durable under the
    softened calibration and cleared the old absolute threshold only by luck;
    the hybrid gate admits them on margin alone.
    """
    router = _laya_router("durable_profile", p_durable=0.61, p_momentary=0.39)
    event = router.route("I work as a data engineer at Acme")
    assert event.should_extract_memory is True


def test_hybrid_gate_ephemeral_regex_vetoes_laya_admission():
    """The ephemeral regex is an absolute veto, even over a confident Laya durable vote."""
    router = _laya_router("durable_profile", p_durable=0.95, p_momentary=0.05)
    event = router.route("I am feeling really tired right now")
    assert event.should_extract_memory is False


def test_hybrid_gate_laya_rejection_without_regex_support():
    """No durable regex hit and Laya says momentary -> not extracted."""
    router = _laya_router("momentary_state", p_durable=0.3, p_momentary=0.7)
    event = router.route("I am visiting my cousin this weekend")
    assert event.should_extract_memory is False
