class ModelNames:
    EMBEDDING = "gemini-embedding-2"
    GEMINI = "gemini-3-flash-preview"
    OLLAMA = "gemma4:31b"
    RERANKER = "rerank-v3.5"

class GlobalVariables:
    EMBEDDING_DIMENSION = 768  # Output dimension for gemini-embedding-2
    EMBEDDING_VERSION = "v1"

    # Chunking Defaults
    CHUNK_TARGET_TOKENS = 350
    CHUNK_MIN_TOKENS = 200
    CHUNK_MAX_TOKENS = 450
    CHUNK_OVERLAP_TOKENS = 50

    # Retrieval Pipeline Defaults
    VECTOR_TOP_K = 20
    LEXICAL_TOP_K = 20
    FUSION_TOP_K = 20
    RERANK_TOP_K = 10
    FINAL_CONTEXT_CHUNKS = 6
    SIMILARITY_THRESHOLD = 0.0
