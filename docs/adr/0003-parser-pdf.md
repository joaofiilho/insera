# ADR 0003: Parser de PDF e chunking estrutural

Status: aceito · 2026-12-19

## Contexto

O plano da Fase 1 previa PyMuPDF para texto e pdfplumber para tabelas. O
Insera é um SaaS de código fechado. PyMuPDF (e o MuPDF por baixo) é distribuído
sob AGPL-3.0 ou licença comercial da Artifex. A leitura da própria Artifex é que
uso em serviço de rede sem abrir o código exige a licença comercial.

## Decisão

1. **Texto, layout e tabelas com pdfplumber (MIT)**, sobre pdfminer.six (MIT).
   Uma única biblioteca extrai linhas com fonte, tamanho e posição, e detecta
   tabelas. O texto dentro da área de uma tabela sai só como markdown, nunca
   duplicado como linha solta.
2. **Renderização para OCR com pypdfium2** (Apache-2.0/BSD-3) e **OCR com
   Tesseract `por`** via pytesseract, acionado por página quando a página tem
   imagem e menos de 25 caracteres extraíveis. Sem Tesseract, o worker sobe com
   aviso; documento todo escaneado falha com erro legível.
3. O parser fica atrás da interface `PdfParser`; o chunker só conhece o modelo
   intermediário (`ParsedDocument`). Trocar para Docling, PyMuPDF licenciado ou
   OCR gerenciado não mexe no chunking.
4. **Chunking estrutural**: títulos pela numeração jurídica (CLÁUSULA PRIMEIRA,
   `1. DO OBJETO`, ANEXO I) e, na falta dela, pela tipografia. Um chunk nunca
   atravessa cláusulas; dentro da cláusula, até 500 tokens com uma sentença de
   sobreposição; tabela inteira em chunk próprio; parágrafo não atravessa página,
   para que `page_start`/`page_end` sejam exatos.
5. Cabeçalhos e rodapés repetidos (linha nas bordas, normalizada sem dígitos,
   presente em todas as páginas de documentos curtos ou em metade das páginas de
   documentos longos) são removidos antes do chunking.

## Consequências

- Desempenho: pdfminer é Python puro. Medido em 0,08 s/página num contrato
  sintético de 25 páginas (≈ 2,5 s para 30 páginas), contra a meta de 60 s.
  Se o volume da Fase 4 exigir, a alternativa é licenciar PyMuPDF ou usar
  pypdfium2 para texto simples, mantendo pdfplumber para tabelas.
- Detecção de tabela depende de linhas de grade. Tabelas sem borda viram texto
  corrido, ainda pesquisável, sem estrutura de colunas.
- Snapshots do chunker (`packages/ingestion/tests/snapshots`) mudam quando a
  regra muda; o diff entra na revisão do PR.
- A contagem de tokens é heurística (3,6 caracteres por token) e superestima de
  leve. O M2 troca pelo tokenizer do modelo de embedding.

## Limpeza de página antes da extração (pdfplumber-2)

O acervo piloto (20 contratos do PNCP, 227 páginas) mostrou três defeitos de geração
de PDF que o parser inicial (pdfplumber-1) indexava como texto válido. Em 20 contratos,
127 de 885 chunks tinham texto invertido e 93 tinham letras dobradas:

1. **Carimbos laterais girados** (assinatura digital, número de folha): saem como linhas
   invertidas misturadas ao corpo ("ADNANREF sad :saossep"). Caracteres não horizontais
   são descartados quando a maioria da página é horizontal.
2. **Página escaneada com carimbo como único texto nativo**: o parser via 200 caracteres
   de texto e não chamava o OCR, então o corpo do contrato nunca era indexado (um dos 20
   contratos, 10 de 11 páginas). Em página dominada por imagem (>= 50% da área) com
   menos texto horizontal que o mínimo, o carimbo é descartado e a página vai para OCR.
3. **Camada de texto duplicada** (texto nativo com um segundo texto por cima, com outra
   fonte e posição ~0,5 pt diferente): sai como "ccoolleettaa". Duplicatas são removidas
   quando somam 30% ou mais dos caracteres da página; abaixo disso, letras repetidas de
   verdade ("ss", "rr") poderiam ser confundidas com duplicatas. A comparação usa grade
   (custo linear); `dedupe_chars` do pdfplumber custava ~0,2 s por página.

Limitações conhecidas: palavras coladas quando o PDF tem espaçamento mínimo entre elas
("MileTrezentoseOitenta" em um dos contratos) e tabelas de uma coluna que viram chunks só
com o cabeçalho.

## Páginas com o corpo desenhado (pdfplumber-3)

O gate do M1 amostrou chunks já indexados e por isso não viu conteúdo ausente: um
contrato (RS, páginas 1 a 6) tem o corpo em curvas vetoriais (1.400 a 5.500 curvas por
página) e só o carimbo de assinatura (~200 caracteres) como texto nativo. A condição de
OCR exigia menos de 25 caracteres, então o corpo nunca entrou no índice, sem erro algum.

Regra atual: a página é candidata a OCR quando tem menos de 300 caracteres visíveis
(linhas e tabelas) e (a) 300 ou mais curvas, ou (b) imagem cobrindo 50% ou mais da área.
O OCR só substitui o texto nativo quando enxerga mais que o dobro dele (ou quando o
nativo tem menos de 25 caracteres), para não piorar páginas legítimas com logotipo ou
desenho. Custo: páginas de assinatura e anexos gráficos passam pelo OCR sem necessidade.

Tesseract roda com `OMP_THREAD_LIMIT=1`: em container com poucos núcleos, as threads do
OpenMP disputam CPU e a chamada chega a travar.

Verificação: `eval/cobertura.py` compara, por página, as palavras de um texto
independente (poppler, ou OCR separado onde há pouco texto) com os chunks que cobrem a
página. Deve fazer parte de todo gate de ingestão, porque amostrar o que foi indexado
não detecta o que ficou de fora.
