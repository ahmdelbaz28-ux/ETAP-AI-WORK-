"""Tests for A-08: ETAP 21 User Guide chapter index & prompt terminology alignment."""

from __future__ import annotations

import json
from pathlib import Path

from agents.prompt_loader import clear_prompt_cache, get_system_prompt
from etap_user_guide.etap_guide_rag import ETAPGuideRAG

ROOT = Path(__file__).resolve().parent.parent


def test_etap21_chapters_index_loaded_and_accurate():
    idx_path = ROOT / "etap_user_guide" / "etap21_chapters_index.json"
    assert idx_path.exists()
    data = json.loads(idx_path.read_text(encoding="utf-8"))
    assert data["total_pages"] == 7632
    chapters = data["chapters"]
    assert len(chapters) == 62
    titles = {c["title"]: c["page"] for c in chapters}
    assert titles["Chapter 15 - Short-Circuit"] == 3029
    assert titles["Chapter 16 - Star Protection and Coordination Analysis"] == 3201
    assert titles["Chapter 18 - Arc Flash"] == 3547
    assert titles["Chapter 19 - Load Flow"] == 4198
    assert titles["Chapter 21 - Motor Acceleration"] == 4385
    assert titles["Chapter 43 - Ground Grid Systems"] == 6339
    assert titles["Chapter 45 - Cable Ampacity and Sizing"] == 6418
    assert titles["Chapter 62 - Communicating with ETAP (DataHub)"] == 7574
    assert titles["Appendix C - Standards"] == 7614


def test_etap_guide_rag_chapter_lookup_preserves_fail_closed_procedures():
    rag = ETAPGuideRAG(guide_path=str(ROOT / "etap_user_guide"))
    refs = rag.lookup_chapter_reference("motor acceleration")
    assert any(r["title"] == "Chapter 21 - Motor Acceleration" and r["page"] == 4385 for r in refs)

    proc = rag.get_etap_procedure("motor acceleration")
    if not rag.chunks:
        # Fail-closed when full PDF chunks directory is absent; expose chapter refs safely
        assert proc["found"] is False
        assert proc["chapter_references"]


def test_prompts_aligned_with_etap21_terminology_and_27_canonical_agents():
    clear_prompt_cache()

    ahmed = get_system_prompt("ahmed_etap_agent")
    assert "27 canonical" in ahmed
    assert "24 AI agents" not in ahmed

    eng = get_system_prompt("etap_engineer_agent")
    assert "Star Protection and Coordination Analysis" in eng
    assert "Motor Acceleration" in eng
    assert "Ground Grid Systems" in eng
    assert "DataHub" in eng
    assert "NEVER GUESS. ALWAYS VERIFY. ALWAYS CITE." in eng

    expert = get_system_prompt("etap_expert_agent")
    assert "Star View" in expert
    assert "Cable Ampacity and Sizing" in expert
    assert "ETAP DataHub" in expert

    motor = get_system_prompt("motor_starting_agent")
    assert "Motor Acceleration" in motor

    earth = get_system_prompt("earth_grid_agent")
    assert "Ground Grid Systems" in earth

    cable = get_system_prompt("cable_sizing_agent")
    assert "Cable Ampacity and Sizing" in cable
    assert "AS 3008" in cable

    prot = (ROOT / "prompts" / "protection_agent.prompt.yaml").read_bytes()
    coord = (ROOT / "prompts" / "coordination_agent.prompt.yaml").read_bytes()
    assert prot == coord, "coordination_agent.prompt.yaml must remain literal byte-copy of protection_agent.prompt.yaml"
    assert b"Star Protection" in prot
