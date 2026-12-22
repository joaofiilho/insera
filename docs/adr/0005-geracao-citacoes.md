# ADR 0005: geração, citações e decomposição de perguntas (M3)

Status: aceito; gate do M3 aprovado em 2026-12-21 (seção final).

## Decisões

**Citação por marcador no texto, com número curto.** O plano prevê
`[c:<chunk_id>]`. O modelo recebe e cita `[c:3]`, e o servidor converte para
chunk_id, documento e página. Copiar UUIDs erra mais e custa tokens.
Alternativa não adotada: as citações nativas da API da Anthropic (blocos
`search_result` com `citations`), que garantem o ponteiro por construção e
devolvem o trecho exato citado. Elas prendem o formato da resposta a um
provedor. Reavaliar no M4 se a interface precisar destacar o trecho exato.

**Citação em dois níveis.** *Válida*: o marcador existe no contexto e resposta
afirmativa cita; é verificada em produção e o gate exige 100%. *Sustentada*: o
trecho citado sustenta a afirmação, segundo o juiz; é medida na avaliação, com
piso de 90%. O streaming entrega texto antes da validação: o cliente precisa
olhar o `status` do evento `done`.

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

## Medição de 2026-12-21 (30 perguntas)

| | answer-v1 (`b07bac5`) | answer-v3 (`e3eb4a5`) |
|---|---|---|
| Acerto (meta >= 70%) | 27/30 | 27/30 |
| Recusas corretas | 9/9 | 9/9 |
| Marcadores válidos e afirmação citada (estrutural) | 30/30 | 30/30 |
| Citação sustentada, segundo o juiz (meta 100%) | 27/30 | 28/30 |
| Latência total p95 | 10,4 s | 13,7 s |
| Custo (respostas + juiz) | US$ 1,85 | US$ 1,81 |

O critério fixado antes da medição exigia 100% de sustentação e não foi
atingido. Em 2026-12-21, depois de ver os números, Felix decidiu que o gate conta
a validade estrutural (100%) e acompanha a sustentação com piso de 90%. Por esse
critério **o gate passou** (acerto 27/30, estrutural 30/30, sustentada 28/30).
Um verificador que confira cada frase antes da entrega fica para avaliação no M4,
junto com a latência. As falhas de
sustentação são detalhes a mais (cargo, nome vindo da pergunta, dedução) ou uma
frase sem marcador, e mudam de pergunta entre rodadas. Os prompts v2 e v3 foram
escritos depois de ver essas falhas: a segunda medição no mesmo conjunto tem
viés otimista.

Erros de acerto: uma comparação sobre o acervo inteiro (limite descrito acima) e
duas recusas indevidas em que responder exigia uma inferência. A decomposição
levou o contexto completo de 19 para 20 das 21. A p95 está acima da meta de 6 s
da Fase 1; a geração responde pela maior parte do tempo.
