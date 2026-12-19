# ADR 0002: Fila de jobs em Postgres no MVP

Status: aceito · 2026-12-19

## Contexto

O documento de arquitetura cita Redis Streams ou SQS como fila inicial. No MVP, o
gargalo de ingestão é parsing e embeddings, não a fila, e há um único tenant ativo.

## Decisão

Tabela `jobs` com reserva via `FOR UPDATE SKIP LOCKED`, exposta à aplicação pela
função `insera_claim_next_job()`. O registro do documento e o job são criados na
mesma transação, sem dual-write entre banco e broker. O worker consome por uma
interface `JobQueue`, para que trocar o backend não mexa no domínio.

## Gatilho de migração

Fase 2: Redis Streams quando houver vários workers e tenants concorrentes, ou
quando a latência de enfileiramento importar. Kafka só quando houver necessidade
de replay ou fan-out para vários consumidores.
