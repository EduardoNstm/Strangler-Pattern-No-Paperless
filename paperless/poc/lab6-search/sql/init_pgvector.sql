CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS unaccent;

-- Configuração de busca textual em português sem acentos (equivalente ao ascii_fold + stemmer do Tantivy)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_ts_config WHERE cfgname = 'pt_unaccent'
    ) THEN
        CREATE TEXT SEARCH CONFIGURATION pt_unaccent ( COPY = portuguese );
        ALTER TEXT SEARCH CONFIGURATION pt_unaccent
            ALTER MAPPING FOR hword, hword_part, word
            WITH unaccent, portuguese_stem;
    END IF;
END
$$;

DROP TABLE IF EXISTS search_documents CASCADE;

CREATE TABLE search_documents (
    id                INTEGER PRIMARY KEY,
    title             TEXT NOT NULL,
    content           TEXT NOT NULL,
    correspondent     TEXT NOT NULL,
    document_type     TEXT NOT NULL,
    storage_path      TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    tags              TEXT[] NOT NULL DEFAULT '{}',
    checksum          VARCHAR(64) NOT NULL,
    asn               INTEGER,
    page_count        INTEGER NOT NULL DEFAULT 1,
    created           DATE NOT NULL,
    modified          TIMESTAMPTZ NOT NULL,
    added             TIMESTAMPTZ NOT NULL,
    owner_id          INTEGER NOT NULL,
    viewer_ids        INTEGER[] NOT NULL DEFAULT '{}',
    notes_text        TEXT NOT NULL DEFAULT '',
    semantic_category TEXT NOT NULL,
    -- Vetor denso de 64 dimensões para Busca Semântica (Cosine Similarity)
    embedding          vector(64) NOT NULL,
    -- Coluna gerada com ponderação léxica: Título (Peso A), Correspondente/Tipo (Peso B), Conteúdo OCR (Peso C), Notas (Peso D)
    search_tsv        tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('portuguese', coalesce(title, '')), 'A') ||
        setweight(to_tsvector('portuguese', coalesce(correspondent, '') || ' ' || coalesce(document_type, '')), 'B') ||
        setweight(to_tsvector('portuguese', coalesce(content, '')), 'C') ||
        setweight(to_tsvector('portuguese', coalesce(notes_text, '')), 'D')
    ) STORED
);

-- 1. Índice Invertido GIN para Full-Text Search (tsvector)
CREATE INDEX idx_search_documents_tsv
    ON search_documents USING GIN (search_tsv);

-- 2. Índices GIN para arrays (tags e permissões RBAC viewer_ids)
CREATE INDEX idx_search_documents_tags
    ON search_documents USING GIN (tags);

CREATE INDEX idx_search_documents_viewers
    ON search_documents USING GIN (viewer_ids);

-- 3. Índices B-Tree para filtros estruturados exatos e ordenação por data/ASN
CREATE INDEX idx_search_documents_doctype
    ON search_documents (document_type);

CREATE INDEX idx_search_documents_correspondent
    ON search_documents (correspondent);

CREATE INDEX idx_search_documents_created
    ON search_documents (created);

CREATE INDEX idx_search_documents_owner
    ON search_documents (owner_id);

-- 4. Índice Vetorial HNSW (Hierarchical Navigable Small World) para Busca Semântica por Cosseno
CREATE INDEX idx_search_documents_embedding_hnsw
    ON search_documents USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 100);
