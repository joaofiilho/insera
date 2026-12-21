# Golden set do MVP

`contratos.yaml`: 30 perguntas sobre o acervo piloto (20 PDFs do PNCP), escritas
pelo Felix. Respostas, fatos e citações foram conferidos contra o texto dos PDFs.
Os PDFs não são versionados; cada documento é identificado por nome e SHA-256.

## Formato

| Campo | Uso no harness |
|---|---|
| `id`, `tipo`, `pergunta` | a pergunta vai ao sistema exatamente como está |
| `sem_resposta` | `true`: o acerto é recusar (dizer que o acervo não informa) |
| `resposta_esperada` | referência para o juiz (LLM ou humano) |
| `fatos` | cada item é uma lista de grafias aceitas; a resposta precisa conter uma de cada |
| `fontes` | documento, página do PDF (começa em 1), cláusula e trecho literal |
| `validar` | ponto que ainda depende de decisão do Felix |

`fatos` é uma checagem barata e necessária, não suficiente: uma resposta pode
conter os números e estar errada. A nota final deve vir do juiz.

Sugestão para o M2: acerto = resposta correta **e** citação em uma das páginas de
`fontes`; para `sem_resposta`, acerto = recusa sem inventar o dado.

## Validação

```bash
uv run python eval/golden/validar.py                 # estrutura
uv run python eval/golden/validar.py --pdfs <pasta>  # SHA-256 e trechos, com o parser da ingestão
```

A segunda forma usa o mesmo parser e OCR da ingestão: um trecho que ela não acha
é um trecho que o sistema também não indexa.

**Falha conhecida (2026-12-21):** 5 erros em `rs-toyota` (Q04, Q12, Q19, Q24,
Q26). O parser lê só o carimbo nativo das páginas escaneadas e não dispara o OCR,
então o corpo do contrato não é indexado. Os trechos foram conferidos por OCR
separado.
