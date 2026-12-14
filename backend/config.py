"""Configuration management for 1212zz-可研智写工作台 backend."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


def _repo_root() -> Path:
    # backend/config.py -> repo root (or plugin dist dir)
    return Path(__file__).resolve().parent.parent


def _resolve_dir(env_key: str, prod_default: str, local_fallback: Path) -> Path:
    val = os.environ.get(env_key, "").strip()
    if val:
        return Path(val)
    prod = Path(prod_default)
    # Use production path if the parent root exists and is writable/present
    if prod.exists():
        return prod
    if prod.parent.exists() and str(prod).startswith("/data/dsh"):
        return prod
    return local_fallback


@dataclass
class WorkbenchConfig:
    host: str
    port: int
    data_dir: Path
    projects_dir: Path
    packs_dir: Path
    mock_dir: Path
    static_dir: Path
    credentials_path: Path
    experts_dir: Path
    skills_dir: Path
    default_pack_id: str = "edu-school"

    @property
    def meta_db_path(self) -> Path:
        return self.data_dir / "workbench.db"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.projects_dir.mkdir(parents=True, exist_ok=True)

    def pack_dir(self, pack_id: Optional[str] = None) -> Path:
        pid = pack_id or self.default_pack_id
        candidate = self.packs_dir / pid
        if candidate.exists() and (
            (candidate / "pack.yaml").exists()
            or (candidate / "standards_kb.json").exists()
            or (candidate / "liangma_demo.json").exists()
        ):
            return candidate
        # Fallback to repo-bundled packs if env/prod dir doesn't have the full pack yet
        local_candidate = _repo_root() / "packs" / pid
        if local_candidate.exists():
            return local_candidate
        return candidate

    def writable_pack_dir(self, pack_id: Optional[str] = None) -> Path:
        """Always target persistent PACKS_DIR/<pack_id> (never ephemeral plugin dist/packs/)."""
        pid = pack_id or self.default_pack_id
        target = self.packs_dir / pid
        target.mkdir(parents=True, exist_ok=True)
        rubric_target = target / "review_rubric.yaml"
        if not rubric_target.exists():
            local_rubric = _repo_root() / "packs" / pid / "review_rubric.yaml"
            if local_rubric.exists():
                try:
                    rubric_target.write_bytes(local_rubric.read_bytes())
                except Exception:
                    pass
        return target


def load_config(overrides: Optional[dict] = None) -> WorkbenchConfig:
    root = _repo_root()
    runtime_root = root / "runtime_data"

    # Static dir: prefer explicit env, else sibling site/ (plugin layout), else frontend/
    static_env = os.environ.get("W1212_STATIC_DIR", "").strip()
    if static_env:
        static_dir = Path(static_env)
    elif (root / "site").exists():
        static_dir = root / "site"
    else:
        static_dir = root / "frontend"

    cfg = WorkbenchConfig(
        host=os.environ.get("W1212_HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=int(os.environ.get("W1212_PORT", "18912")),
        data_dir=_resolve_dir("W1212_DATA_DIR", "/data/dsh/1212zz/workbench", runtime_root / "workbench"),
        projects_dir=_resolve_dir("W1212_PROJECTS_DIR", "/data/dsh/1212zz/可研项目", runtime_root / "projects"),
        packs_dir=_resolve_dir("W1212_PACKS_DIR", "/data/dsh/1212zz/packs", root / "packs"),
        mock_dir=_resolve_dir(
            "W1212_MOCK_DIR",
            "/data/dsh/1212zz/mock-intake-kit/丰台丽泽九年一贯制学校-全套模拟提资包",
            root / "mock-intake-kit" / "丰台丽泽九年一贯制学校-全套模拟提资包",
        ),
        static_dir=static_dir,
        credentials_path=Path(os.environ.get("W1212_CREDENTIALS_PATH", "/data/dsh/.credentials.yaml")),
        experts_dir=Path(os.environ.get("W1212_EXPERTS_DIR", "/data/dsh/storages/workdsh_experts")),
        skills_dir=Path(os.environ.get("W1212_SKILLS_DIR", "/data/dsh/agents/skills")),
    )
    if overrides:
        for k, v in overrides.items():
            if hasattr(cfg, k):
                if k in {
                    "data_dir", "projects_dir", "packs_dir", "mock_dir",
                    "static_dir", "credentials_path", "experts_dir", "skills_dir",
                } and not isinstance(v, Path):
                    v = Path(v)
                setattr(cfg, k, v)
    cfg.ensure_dirs()
    return cfg
