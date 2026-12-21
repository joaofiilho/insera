# ADR 0004: retrieval híbrido (embeddings, BM25 e RRF)

Data: 2026-12-21. Estado: proposto. O gate do M2 (recall@12 ≥ 90%) ainda não foi
medido com o modelo de embedding real.

## Decisão

- **Embeddings:** Voyage `voyage-4`, 1024 dimensões, atrás de `EmbeddingProvider`.
  Endpoint síncrono; a Batch API (-33%) não consome a cota grátis e tem janela de
  horas.
- **Contexto do documento:** todo chunk leva a abertura do documento (até 500
  caracteres), tanto no texto embedado quanto no índice lexical. A cláusula de
  multa não diz de que contrato é; as perguntas dizem.
- **Lexical:** BM25 calculado em SQL sobre o `tsvector` em português, com OR dos
  termos da pergunta. `ts_rank_cd` não tem IDF.
- **Fusão:** RRF (k = 60), 40 candidatos por lado, 12 finais, numa única query.
- **HNSW sob RLS:** `hnsw.iterative_scan = strict_order` definido por transação
  (exige pgvector ≥ 0.8).

## Medições (acervo piloto: 20 PDFs, 830 chunks, 21 perguntas com resposta)

Só busca lexical:

| Configuração | recall@5 | recall@12 | MRR |
|---|---|---|---|
| `ts_rank_cd`, sem contexto | 0,19 | 0,24 | 0,13 |
| BM25, sem contexto | 0,43 | 0,48 | 0,37 |
| BM25 com contexto | 0,43 | 0,71 | 0,50 |

Nenhuma falha é de ingestão: os trechos citados estão todos no índice.

Ressalva: as duas melhorias foram escolhidas olhando o golden set, que tem só 21
perguntas respondíveis (cada uma vale 4,8 p.p.). Os números servem para comparar
configurações, não para prever o desempenho em outro acervo.

## Consequências e gatilhos

- O BM25 em SQL custa proporcionalmente aos chunks do tenant que casam algum
  termo. Acima de ~100 mil chunks por tenant, trocar por índice BM25 dedicado.
- O contexto pela abertura do documento é fraco quando um PDF reúne vários atos
  (diário oficial) ou começa com capa. Evolução: resumo por documento via LLM.
- Se o híbrido ficar abaixo de 90%, o próximo passo é o reranker (risco R2 do
  plano).
- Os CTEs são `MATERIALIZED`: sem estatísticas (logo após uma carga) o planner
  recalculava agregados por linha, 2 s em vez de 50 ms.
