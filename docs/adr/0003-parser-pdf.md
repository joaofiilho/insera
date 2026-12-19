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
