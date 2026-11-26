"""Tests for file search, cleanup duplicate/temp analysis, browser detection, and coding sandbox."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from ai.coding_agent import AutonomousCodingAgent
from ai.model_manager import ModelManager
from automation.browser_control import BrowserController, detect_browsers
from config.settings import SettingsManager
from core.permissions import PermissionDecision, PermissionManager
from tools.file_manager import FileManagerTool
from tools.file_search import FileSearchTool


def test_file_search_and_cleanup_analysis(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    pm = PermissionManager(sm)

    work = tmp_path / "scan_root"
    work.mkdir()
    (work / "wedding_album_draft.docx").write_text("draft", encoding="utf-8")
    (work / "notes.txt").write_text("hello", encoding="utf-8")
    (work / "old_cache.tmp").write_text("tmpdata", encoding="utf-8")
    (work / "empty.log").write_text("", encoding="utf-8")
    (work / "photo.jpg").write_bytes(b"IMGDATA12345")
    (work / "photo_copy.jpg").write_bytes(b"IMGDATA12345")

    fst = FileSearchTool(sm, pm)
    matches = fst.search("wedding album", folder=str(work))
    assert matches and matches[0].name == "wedding_album_draft.docx"

    fmt = FileManagerTool(sm, pm)
    report = fmt.analyze_cleanup(folder=str(work))
    categories = {c.category for c in report.candidates}
    assert "Temporary File" in categories
    assert "Duplicate" in categories
    # Nothing deleted during analysis!
    assert (work / "old_cache.tmp").exists()
    assert (work / "photo_copy.jpg").exists()

    # Deletion denied without approval
    res_denied = fmt.delete_to_recycle_bin([str(work / "old_cache.tmp")])
    assert not res_denied["ok"]
    assert (work / "old_cache.tmp").exists()


def test_browser_detection_and_preference(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    pm = PermissionManager(sm)
    bc = BrowserController(sm, pm)

    detected = detect_browsers(sm)
    assert detected["brave"] is not None or detected["edge"] is not None

    name_default, path_default = bc.resolve_browser("")
    assert name_default == "brave"
    assert path_default is not None

    name_edge, path_edge = bc.resolve_browser("edge")
    assert name_edge == "edge"
    assert path_edge is not None


def test_coding_agent_with_mocked_llm_creates_and_runs_python_project(tmp_path: Path):
    sm = SettingsManager(user_config_path=tmp_path / "cfg.json")
    sm.set("app.workspace_dir", str(tmp_path / "projects"), persist=False)
    pm = PermissionManager(sm, confirmation_callback=lambda req: PermissionDecision(approved=True))

    mock_client = MagicMock()
    mock_client.list_models.return_value = [MagicMock(name="qwen2.5-coder:3b")]
    # Make .name attribute return actual string
    mock_client.list_models.return_value[0].name = "qwen2.5-coder:3b"
    mock_client.chat.return_value = """
    {
      "summary": "Simple expense tracker CLI with tests",
      "dependencies": [],
      "files": {
        "tracker.py": "def add_expense(items, title, amount):\\n    items.append((title, float(amount)))\\n    return sum(a for _, a in items)\\n\\nif __name__ == '__main__':\\n    print('Total:', add_expense([], 'Tea', 20))\\n",
        "test_tracker.py": "import unittest\\nfrom tracker import add_expense\\n\\nclass TestTracker(unittest.TestCase):\\n    def test_add(self):\\n        self.assertEqual(add_expense([], 'Bus', 50), 50.0)\\n\\nif __name__ == '__main__':\\n    unittest.main()\\n"
      },
      "test_command": "python -m unittest test_tracker.py",
      "run_command": "python tracker.py"
    }
    """

    mm = ModelManager(sm, client=mock_client)
    agent = AutonomousCodingAgent(sm, mm, pm)
    result = agent.create_and_run_project("expense_tracker", "Simple expense tracker")

    assert result.ok
    assert result.test_passed
    assert result.run_passed
    assert "Total: 20.0" in result.stdout
