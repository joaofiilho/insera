-- Executado uma vez na criação do volume local.
-- Extensões não "trusted" (pgvector) são criadas pelo administrador.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS unaccent;

-- Papel de grupo que recebe os privilégios (as migrações fazem os GRANTs).
CREATE ROLE insera_app NOLOGIN;

-- Usuário de login da API e do worker: membro de insera_app, sem ser dono das
-- tabelas nem superusuário. Senha só para desenvolvimento local.
CREATE ROLE insera_api LOGIN PASSWORD 'insera-dev-only' IN ROLE insera_app;
