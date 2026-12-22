# ADR 0004: retrieval híbrido (embeddings, BM25 e RRF)

Data: 2026-12-21. Estado: aceito (gate do M2 medido e aprovado).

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

## Híbrido medido e reranker

Híbrido com `voyage-4`, sem reranker: recall@5 0,62, recall@12 0,86 (18/21), MRR
0,72, sem falha de ingestão. Abaixo do gate de 90%, o que aciona o risco R2 do
plano: o reranker (`rerank-3`) sai da Fase 3 para o M2. Ele reordena os 40
primeiros do RRF; se falhar na consulta, vale a ordem do RRF.

Com o reranker: recall@5 0,81, **recall@12 0,905 (19/21)**, MRR 0,80, p95 de
busca abaixo de 0,7 s, igual em duas rodadas (`eval/baseline/hibrido-rerank.json`).

A margem é zero: uma pergunta a menos reprova. Das duas que faltam, uma é uma
comparação entre quatro documentos (2 de 4 fontes), que pede decomposição da
pergunta ou diversificação por documento, a avaliar no M3.

## Consequências e gatilhos

- O BM25 em SQL custa proporcionalmente aos chunks do tenant que casam algum
  termo. Acima de ~100 mil chunks por tenant, trocar por índice BM25 dedicado.
- O contexto pela abertura do documento é fraco quando um PDF reúne vários atos
  (diário oficial) ou começa com capa. Evolução: resumo por documento via LLM.
- Os CTEs são `MATERIALIZED`: sem estatísticas (logo após uma carga) o planner
  recalculava agregados por linha, 2 s em vez de 50 ms.
