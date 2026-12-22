# ADR 0005: geração, citações e decomposição de perguntas (M3)

Status: aceito em 2026-12-22; números do gate na seção final.

## Decisões

**Citação por marcador no texto, com número curto.** O plano prevê
`[c:<chunk_id>]`. O modelo recebe e cita `[c:3]`, e o servidor converte para
chunk_id, documento e página. Copiar UUIDs erra mais e custa tokens.
Alternativa não adotada: as citações nativas da API da Anthropic (blocos
`search_result` com `citations`), que garantem o ponteiro por construção e
devolvem o trecho exato citado. Elas prendem o formato da resposta a um
provedor. Reavaliar no M4 se a interface precisar destacar o trecho exato.

**"Citação válida" tem três condições**: o marcador existe no contexto, resposta
afirmativa cita, e o trecho citado sustenta a afirmação (juiz). As duas
primeiras são verificadas em produção; a terceira, só na avaliação. O streaming
entrega texto antes da validação: o cliente precisa olhar o `status` do evento
`done`.

**Recusa por frase fixa** no início da resposta, detectável sem segundo modelo.

**Decomposição de perguntas.** Uma chamada a um modelo barato (Haiku 5.5) lista
buscas extras quando a pergunta compara ou reúne várias coisas; pergunta simples
segue com a busca medida no M2. Os resultados são intercalados, até 20 trechos.
Custo: uma chamada a mais em toda consulta (latência). Falha do planejador não
derruba a consulta.

Limite conhecido: perguntas sobre o acervo inteiro ("quantos contratos são por
dispensa?") não se resolvem com recuperação de trechos, por mais buscas que se
façam. A solução é extrair metadados estruturados na ingestão (modalidade,
partes, valores, vigência) e consultá-los por SQL (Fase 3).

**Modelo**: Claude Opus 5.5 com effort `medium`, como no plano. O Opus 5.6 tem o
mesmo preço; trocar é configuração (`INSERA_LLM_MODEL`) e deve ser medido no
golden set.

**Juiz**: Claude Sonnet 5.6, diferente do modelo avaliado.

**Avaliação no GitHub Actions sobre índice congelado.** A API da Anthropic recusa
chaves do Console a partir do ambiente de nuvem de desenvolvimento, e o CI não
tem os PDFs nem OCR. `eval/indice/acervo.json.gz` guarda chunks e vetores dos 20
PDFs públicos; busca, geração e juiz rodam de verdade. O texto contém dados
pessoais que já são públicos no PNCP. Índice de documento de cliente nunca vai
para o repositório.

## Serve também a ContábilFlow e Setorama

`LLMProvider` com custo por chamada, validação de citações e o harness com juiz
não dependem do domínio de contratos.
