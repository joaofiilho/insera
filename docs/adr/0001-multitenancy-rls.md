# ADR 0001: Multi-tenancy com Row-Level Security desde o primeiro schema

Status: aceito · 2026-12-19

## Contexto

O Insera atende empresas B2B que entregam contratos e documentos com dados
pessoais. Vazamento entre clientes é o pior incidente possível para o produto. O
roadmap original deixava o isolamento para a Fase 2. Fazer o retrofit de
`tenant_id` em tabelas com dados reais exige migração de dados e auditoria de
todas as queries.

## Decisão

1. Toda tabela de dados de cliente tem `tenant_id` e chave primária composta
   `(tenant_id, id)`. Referências entre tabelas usam FKs compostas, então um chunk
   não aponta para documento de outro tenant mesmo com bug de escrita.
2. RLS habilitado em todas essas tabelas, com política `tenant_isolation` aplicada
   ao papel `insera_app`. O tenant vem de `app.tenant_id`, definido com
   `set_config(..., true)` (equivalente a `SET LOCAL`) no início de cada transação.
3. Sem `app.tenant_id`, a função `insera_current_tenant()` lança erro: falha
   fechada, nunca "retorna tudo".
4. Papéis separados:
   - dono do schema (migrações);
   - `insera_app` (NOLOGIN), que recebe os GRANTs;
   - um usuário de login por ambiente, membro de `insera_app`.
   O usuário da aplicação nunca é dono das tabelas, superusuário nem BYPASSRLS.
   `verify_app_role()` recusa iniciar a API e o worker se isso for violado.
5. Operações que precisam rodar antes de conhecer o tenant ficam em funções
   `SECURITY DEFINER` estreitas, com `search_path` fixo:
   - `insera_resolve_api_key(prefix)`, para autenticação;
   - `insera_claim_next_job()`, para o worker pegar jobs de qualquer tenant.

## Por que não `FORCE ROW LEVEL SECURITY`

Com FORCE, o dono também passa pelas políticas, e as funções `SECURITY DEFINER`
(que rodam como dono) passariam a exigir tenant. Isso inviabiliza autenticação e
fila. Superusuários e papéis com BYPASSRLS ignoram RLS de qualquer forma. A
proteção equivalente é não deixar a aplicação conectar como dono, o que
`verify_app_role()` garante na inicialização. Qualquer outro papel sem política
cai no default deny do RLS.

## Consequências

- Os testes de isolamento rodam com papéis não superusuários, porque um
  superusuário mascararia falhas de RLS. Eles são obrigatórios no CI.
- Pooler em modo transação (PgBouncer, Neon, Supabase) é seguro, porque o tenant
  não sobrevive ao fim da transação.
- Evolução: particionar `chunks` por tenant quando um tenant passar de ~1M chunks;
  tenants grandes podem migrar para banco dedicado sem mudar a aplicação.
