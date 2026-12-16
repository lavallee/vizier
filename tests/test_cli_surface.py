from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

import vizier
from vizier.cli import main
from vizier.mcp_server import mcp


def test_cli_exposes_expected_command_surface():
    expected_top_level = {
        "analyze",
        "caption",
        "critique",
        "db",
        "doctor",
        "eval",
        "ingest",
        "ink",
        "mcp",
        "patterns",
        "recommend-form",
        "review-spec",
        "show",
        "explore",
        "snapshot",
        "stats",
        "suggest-palette",
        "suggest-ramp",
        "validate",
    }

    assert expected_top_level <= set(main.commands)
    assert {"build", "embed", "search", "similar", "stats"} <= set(
        main.commands["db"].commands
    )
    assert {"export", "list"} <= set(main.commands["patterns"].commands)
    assert {"full", "informed", "judge", "naive", "results"} <= set(
        main.commands["eval"].commands
    )


def test_cli_exposes_pre_render_journalism_guide():
    assert "guide" in main.commands


def test_cli_version_option():
    runner = CliRunner()
    res = runner.invoke(main, ["--version"])
    assert res.exit_code == 0
    assert f"vizier, version {vizier.__version__}" in res.output


def test_cli_help_preserves_example_lines():
    runner = CliRunner()
    show_help = runner.invoke(main, ["show", "--help"])
    assert show_help.exit_code == 0
    assert "\n      vizier show examples/rent-trends.csv --for " in show_help.output
    assert "\n      vizier show examples/rent-trends.csv --x year " in show_help.output

    explore_help = runner.invoke(main, ["explore", "--help"])
    assert explore_help.exit_code == 0
    assert "\n      vizier explore examples/rent-trends.csv\n" in explore_help.output
    assert "\n      vizier explore examples/rent-trends.csv --focus " in explore_help.output


def test_mcp_server_version_and_tools():
    assert mcp._mcp_server.version == vizier.__version__
    tool_names = set(mcp._tool_manager._tools.keys())
    expected_tools = {
        "search",
        "find_similar",
        "lookup",
        "list_principles",
        "list_rubrics",
        "list_sources",
        "stats",
        "list_patterns",
        "get_pattern",
        "validate_palette",
        "check_contrast",
        "analyze_artifact",
        "suggest_palette",
        "suggest_ramp",
        "ink_on",
        "recommend_form",
        "implementation_guide",
        "show",
        "explore",
        "review_chart_spec",
    }
    assert tool_names == expected_tools


def test_package_has_py_typed_marker():
    pkg_dir = Path(vizier.__file__).resolve().parent
    assert (pkg_dir / "py.typed").is_file()


def test_llms_txt_synced_and_mentions_vega_lite():
    repo_root = Path(__file__).resolve().parent.parent
    root_llms = repo_root / "llms.txt"
    docs_llms = repo_root / "docs" / "llms.txt"
    assert root_llms.read_bytes() == docs_llms.read_bytes()
    assert "vega-lite" in root_llms.read_text(encoding="utf-8")


def test_docs_html_has_no_inline_gtm():
    repo_root = Path(__file__).resolve().parent.parent
    docs_dir = repo_root / "docs"
    offenders: list[str] = []
    for html_file in sorted(docs_dir.rglob("*.html")):
        text = html_file.read_text(encoding="utf-8")
        if "googletagmanager.com" in text or "GTM-" in text:
            offenders.append(str(html_file.relative_to(repo_root)))
    assert offenders == [], f"Inline GTM found in docs HTML: {offenders}"
