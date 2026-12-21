"""Administração de tenants e API keys: ``uv run insera-admin --help``.

Conecta como dono do schema (``INSERA_DATABASE_OWNER_URL``), porque criar tenant
é operação de plataforma, fora do escopo de qualquer tenant. Nunca é exposto
pela API.
"""

from __future__ import annotations

import argparse
import os
import sys

import psycopg
from sqlalchemy.engine import make_url

from insera_api.keys import generate_api_key


def _connect() -> psycopg.Connection[tuple[object, ...]]:
    url = os.environ.get("INSERA_DATABASE_OWNER_URL")
    if not url:
        sys.exit("Defina INSERA_DATABASE_OWNER_URL")
    dsn = make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)
    return psycopg.connect(dsn)


def create_tenant(slug: str, name: str) -> None:
    with _connect() as conn:
        row = conn.execute(
            "INSERT INTO tenants (slug, name) VALUES (%s, %s) RETURNING id", (slug, name)
        ).fetchone()
    assert row is not None
    print(row[0])


def create_api_key(slug: str, scopes: list[str]) -> None:
    new = generate_api_key()
    with _connect() as conn:
        row = conn.execute(
            "INSERT INTO api_keys (tenant_id, prefix, key_hash, scopes)"
            " SELECT id, %s, %s, %s FROM tenants WHERE slug = %s RETURNING id",
            (new.prefix, new.key_hash, scopes, slug),
        ).fetchone()
    if row is None:
        sys.exit(f"tenant {slug!r} não existe")
    print(new.key)
    print("Guarde a chave agora: ela não pode ser recuperada.", file=sys.stderr)


def backfill_embeddings(model: str) -> None:
    """Enfileira um job por documento indexado com chunks sem vetor do modelo."""
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO jobs (tenant_id, kind, payload)"
            " SELECT d.tenant_id, 'embed_document',"
            "        jsonb_build_object('document_id', d.id::text)"
            "   FROM documents d"
            "  WHERE d.status = 'indexed'"
            "    AND EXISTS (SELECT 1 FROM chunks c"
            "                 WHERE c.tenant_id = d.tenant_id AND c.document_id = d.id"
            "                   AND c.embedding_model IS DISTINCT FROM %s)"
            "    AND NOT EXISTS (SELECT 1 FROM jobs j"
            "                     WHERE j.tenant_id = d.tenant_id AND j.kind = 'embed_document'"
            "                       AND j.status IN ('queued', 'running')"
            "                       AND j.payload->>'document_id' = d.id::text)",
            (model,),
        )
        print(f"{cur.rowcount} documento(s) enfileirado(s)")


def main() -> None:
    parser = argparse.ArgumentParser(prog="insera-admin")
    sub = parser.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("create-tenant")
    t.add_argument("slug")
    t.add_argument("name")
    k = sub.add_parser("create-api-key")
    k.add_argument("slug")
    k.add_argument("--scope", action="append", choices=["ingest", "query"])
    b = sub.add_parser("backfill-embeddings", help="gera embeddings que faltam")
    b.add_argument("--model", default="voyage-4", help="o mesmo do worker")
    args = parser.parse_args()
    if args.cmd == "create-tenant":
        create_tenant(args.slug, args.name)
    elif args.cmd == "backfill-embeddings":
        backfill_embeddings(args.model)
    else:
        create_api_key(args.slug, args.scope or ["ingest", "query"])


if __name__ == "__main__":
    main()
