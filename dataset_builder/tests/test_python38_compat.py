import ast
from pathlib import Path


def test_source_parses_with_python38_grammar():
    source_dir = Path(__file__).parents[1] / "src"
    for path in source_dir.glob("*.py"):
        ast.parse(path.read_text(), filename=str(path), feature_version=(3, 8))
