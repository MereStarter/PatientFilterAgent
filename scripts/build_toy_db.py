"""生成 data/toy_ehr.sqlite（toy 自测库，不依赖真实数据）。

用法：
    python scripts/build_toy_db.py [out_path]
默认输出 data/toy_ehr.sqlite（已被 .gitignore 排除）。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.tools.toy_db import build_toy_db, REPO_ROOT  # noqa: E402

if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else str(REPO_ROOT / "data" / "toy_ehr.sqlite")
    build_toy_db(out)
    print("done:", out)
