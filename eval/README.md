# Avaliação

| Script | Mede |
|---|---|
| `golden/validar.py` | o golden set é consistente com os PDFs |
| `cobertura.py` | cada página do acervo foi indexada (rodar em todo PDF novo) |
| `recall.py` | o retrieval encontra o trecho certo (gate do M2) |

## recall.py

```bash
set -a && . ./.env && set +a      # banco migrado e, no modo híbrido, a chave da Voyage
uv run python eval/recall.py --pdfs <acervo> --out eval/baseline/hibrido.json
uv run python eval/recall.py --pdfs <acervo> --baseline eval/baseline/hibrido.json
```

Cria um tenant temporário, indexa o acervo, mede e apaga o tenant. Uma pergunta
conta como acerto no `recall@k` quando **todas** as suas fontes estão no top-k.
Antes de culpar a busca, o relatório confere se o trecho existe no índice: falhas
de ingestão aparecem como `INGESTÃO`. As 9 perguntas de recusa ficam para o M3.

Experimentos: `--modo lexical|vector`, `--max-tokens`, `--sem-cabecalho`,
`--top-k`, `--candidatos`, `--peso-lexical`, `--rrf-k`, `--rerank`,
`--rerank-candidatos`. A saída do parser (OCR) e
os vetores ficam em cache em `~/.cache/insera-eval`.

Conta Voyage sem forma de pagamento: defina `INSERA_EMBEDDING_BATCH_TOKENS=8000`.
A medição fica bem mais lenta e a latência impressa inclui a espera do rate
limit, então não vale para a meta de p95.

O CI testa o harness com dados sintéticos; a medição no acervo real é manual,
porque os PDFs não são versionados.
