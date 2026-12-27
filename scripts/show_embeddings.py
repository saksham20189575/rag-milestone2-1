#!/usr/bin/env python3
"""Inspect stored chunk embeddings from the local index.

Examples:
  uv run python scripts/show_embeddings.py
  uv run python scripts/show_embeddings.py --scheme hdfc-mid-cap-fund-direct-growth
  uv run python scripts/show_embeddings.py --topic exit_load --full
  uv run python scripts/show_embeddings.py --chunk-id 'groww-hdfc-silver-etf-fof#exit_load-02' --full
  uv run python scripts/show_embeddings.py --json-out data/index/embeddings_preview.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

# Allow running as ``python scripts/show_embeddings.py`` from the repo root.
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.config import get_settings
from src.retrieval.store import IndexStore


def _l2_norm(vector: list[float]) -> float:
    return math.sqrt(sum(x * x for x in vector))


def _preview(vector: list[float], head: int = 8, tail: int = 4) -> str:
    if len(vector) <= head + tail:
        return "[" + ", ".join(f"{x:.6f}" for x in vector) + "]"
    front = ", ".join(f"{x:.6f}" for x in vector[:head])
    back = ", ".join(f"{x:.6f}" for x in vector[-tail:])
    return f"[{front}, …, {back}]"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Show embeddings for indexed mutual-fund FAQ chunks.",
    )
    parser.add_argument(
        "--scheme",
        help="Filter by scheme_id (e.g. hdfc-mid-cap-fund-direct-growth).",
    )
    parser.add_argument(
        "--topic",
        help="Filter by topic tag (e.g. expense_ratio, exit_load).",
    )
    parser.add_argument(
        "--chunk-id",
        help="Show a single chunk_id.",
    )
    parser.add_argument(
        "--source-id",
        help="Filter by source_id (e.g. groww-hdfc-mid-cap).",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="Print the full embedding vector (all dimensions).",
    )
    parser.add_argument(
        "--head",
        type=int,
        default=8,
        help="Preview: number of leading dimensions (default: 8).",
    )
    parser.add_argument(
        "--content-chars",
        type=int,
        default=160,
        help="Max characters of chunk text to show (default: 160; 0 = hide).",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        help="Write all matching rows (with full vectors) to this JSON file.",
    )
    parser.add_argument(
        "--index-dir",
        type=Path,
        help="Override index directory (default: settings.index_dir).",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    settings = get_settings()
    index_dir = args.index_dir or settings.index_dir

    store = IndexStore(settings=settings, index_dir=index_dir)
    try:
        model = store.get_meta("embedding_model") or "(unknown)"
        dim = store.get_meta("embedding_dimension") or "?"
        print(f"Index: {index_dir}")
        print(f"Model: {model}  dim={dim}  documents={store.document_count()}  chunks={store.chunk_count()}")
        print()

        if args.chunk_id:
            chunk = store.get_chunk(args.chunk_id)
            chunks = [chunk] if chunk else []
        else:
            chunks = store.list_chunks(
                scheme_id=args.scheme,
                source_id=args.source_id,
                topics=[args.topic] if args.topic else None,
            )

        if not chunks:
            print("No matching chunks.")
            return 1

        rows: list[dict[str, object]] = []
        missing = 0
        for chunk in chunks:
            vector = store.get_stored_embedding(chunk.chunk_id)
            if vector is None:
                missing += 1
                print(f"• {chunk.chunk_id}")
                print("  embedding: MISSING")
                print()
                continue

            text = chunk.content.replace("\n", " \\n ")
            if args.content_chars > 0 and len(text) > args.content_chars:
                text = text[: args.content_chars] + "…"

            print(f"• {chunk.chunk_id}")
            print(f"  scheme={chunk.scheme_id}  topics={chunk.topics}  tokens≈{chunk.token_count}")
            if args.content_chars > 0:
                print(f"  text: {text}")
            print(f"  dim={len(vector)}  L2={_l2_norm(vector):.6f}")
            if args.full:
                print("  vector: [" + ", ".join(f"{x:.8f}" for x in vector) + "]")
            else:
                print(f"  vector: {_preview(vector, head=args.head)}")
            print()

            rows.append(
                {
                    "chunk_id": chunk.chunk_id,
                    "source_id": chunk.source_id,
                    "scheme_id": chunk.scheme_id,
                    "topics": list(chunk.topics),
                    "section_title": chunk.section_title,
                    "token_count": chunk.token_count,
                    "content": chunk.content,
                    "embedding_model": model,
                    "dimension": len(vector),
                    "l2_norm": _l2_norm(vector),
                    "embedding": vector,
                }
            )

        print(f"Shown: {len(rows)}  missing embeddings: {missing}")

        if args.json_out:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(
                json.dumps(rows, indent=2) + "\n",
                encoding="utf-8",
            )
            print(f"Wrote {len(rows)} rows → {args.json_out}")
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
