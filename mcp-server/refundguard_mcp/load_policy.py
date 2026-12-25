"""Load policy/*.md into pgvector, one chunk per `## ` section.

Usage: DATABASE_URL=postgresql://... python -m refundguard_mcp.load_policy [policy_dir]
Needs a role that can write policy_chunks (the owner role), not the MCP server's read-only role.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import psycopg

from refundguard_mcp.embeddings import make_embedder, to_pgvector


def slug(heading: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")


def chunk(markdown: str) -> list[tuple[str, str, str]]:
    """Returns (anchor, heading, text) per `## ` section."""
    out = []
    for block in re.split(r"^## ", markdown, flags=re.MULTILINE)[1:]:
        heading, _, body = block.partition("\n")
        heading = heading.strip()
        out.append((slug(heading), heading, f"{heading}\n{body.strip()}"))
    return out


def load(dsn: str, policy_dir: Path) -> int:
    embedder = make_embedder()
    rows = 0
    with psycopg.connect(dsn) as conn:
        for path in sorted(policy_dir.glob("*.md")):
            chunks = chunk(path.read_text())
            vectors = embedder.embed([c[2] for c in chunks])
            conn.execute("DELETE FROM policy_chunks WHERE doc_name = %s", (path.name,))
            for (anchor, heading, text), vec in zip(chunks, vectors, strict=True):
                conn.execute(
                    "INSERT INTO policy_chunks (doc_name, anchor, heading, chunk_text, embed_model, embedding) "
                    "VALUES (%s, %s, %s, %s, %s, %s::vector)",
                    (path.name, anchor, heading, text, embedder.name, to_pgvector(vec)))
                rows += 1
    return rows


def main() -> None:
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        sys.exit("DATABASE_URL is required")
    policy_dir = Path(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("POLICY_DIR", "policy"))
    n = load(dsn, policy_dir)
    print(f"loaded {n} policy chunks from {policy_dir}")


if __name__ == "__main__":
    main()
