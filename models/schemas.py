"""Pydantic schemas for API request/response models."""

from datetime import datetime
from enum import Enum
from typing import Annotated, List, Optional, Dict, Any, Literal
from pydantic import AfterValidator, BaseModel, BeforeValidator, Field


def default_ai_provider() -> str:
    """The provider a request means when it names none: the deployment's own
    (AI_PROVIDER), so an API client on an on-prem install reaches its private
    endpoint rather than a cloud provider it may be forbidden from using."""
    from config import settings

    return (settings.ai_provider or "").strip() or "anthropic"


AIProviderName = Annotated[
    str,
    BeforeValidator(lambda name: name or default_ai_provider()),
    Field(default_factory=default_ai_provider,
          description="AI provider, such as 'anthropic', 'openai', 'openai_compatible' or 'ollama'. "
                      "Omitted = the deployment's own (AI_PROVIDER)."),
]


def normalize_depth(depth: str) -> str:
    """The canonical answer depth: "quick" or "deep". "research" is the pre-R9
    spelling of "deep" and is accepted for one release wherever a depth is."""
    return "deep" if depth == "research" else depth


# What a request may send as a depth; the value the code sees is always
# "quick" or "deep".
AnswerDepth = Annotated[Literal["quick", "deep", "research"], AfterValidator(normalize_depth)]

# Optional presentation style for Ask / Rewrite responses.
AnswerStyle = Literal["default", "concise", "table", "brief", "compare"]


class ChunkMetadata(BaseModel):
    """Metadata for a single text chunk."""

    chunk_id: str = Field(..., description="Unique identifier for the chunk")
    document_id: str = Field(..., description="Parent document identifier")
    filename: str = Field(..., description="Original filename")
    page_number: int = Field(..., description="Page number or section number (1-indexed)")
    chunk_index: int = Field(..., description="Index of chunk within the page")
    text: str = Field(..., description="Chunk text content")

    # v3.0: Format-aware metadata
    source_format: Optional[str] = Field(None, description="Source format: pdf, txt, docx, csv, md, json")
    extraction_method: Optional[str] = Field(None, description="Extraction method: text, ocr, hybrid")

    # v3.0: CSV-specific metadata (for row-level indexing)
    csv_row_number: Optional[int] = Field(None, description="Original row number in CSV (for CSV chunks)")
    csv_columns: Optional[List[str]] = Field(None, description="Column names for CSV row")
    csv_values: Optional[Dict[str, Any]] = Field(None, description="Column-value pairs for CSV row")

    # v3.0: Code-specific metadata (for source code indexing)
    language: Optional[str] = Field(None, description="Programming language: pascal, delphi, modula2, assembly")
    unit_name: Optional[str] = Field(None, description="Unit/module name for code files")
    symbol_name: Optional[str] = Field(None, description="Function/procedure/class name")
    symbol_type: Optional[str] = Field(None, description="Symbol type: procedure, function, class, record, macro, label")
    line_start: Optional[int] = Field(None, description="Starting line number in source file")
    line_end: Optional[int] = Field(None, description="Ending line number in source file")
    parent_symbol: Optional[str] = Field(None, description="Parent class/module for nested symbols")


class DocumentMetadata(BaseModel):
    """Metadata for an indexed document."""

    document_id: str = Field(..., description="Unique identifier for the document")
    filename: str = Field(..., description="Original filename")
    total_pages: int = Field(..., description="Total number of pages")
    total_chunks: int = Field(..., description="Total number of chunks created")
    indexed_at: str = Field(default="", description="ISO timestamp of indexing")

    # v3.0: Document-level versioning and format info
    source_format: Optional[str] = Field(None, description="Source format: pdf, txt, docx, csv, md, json")
    extraction_method: Optional[str] = Field(None, description="Primary extraction method used")
    embedding_model: Optional[str] = Field(None, description="Embedding model used for this document")
    chunk_size: Optional[int] = Field(None, description="Chunk size used during indexing")
    chunk_overlap: Optional[int] = Field(None, description="Chunk overlap used during indexing")
    schema_version: str = Field(default="3.1", description="Schema version for migration compatibility")

    # v3.1: Local file reference support
    source_path: Optional[str] = Field(None, description="Original filesystem path for local references")
    source_type: str = Field(default="upload", description="Source type: 'upload', 'local_reference', or 'url' (source_path holds the link)")

    # v3.2: Prompt injection warnings (page_num -> scan result dict)
    injection_warnings: Optional[Dict[str, Any]] = Field(None, description="Flagged pages with injection scan details")
    # v3.7: admin outcome. "dismissed" means a person looked and the warning
    # stays on the source but is no longer a task. None means nobody has.
    injection_review: Optional[str] = Field(None, description="dismissed, or None when the warning is still open")

    # v3.3: Governance — attribution, labels, and the content-policy decision
    uploaded_by: Optional[str] = Field(None, description="Verified identity that added the document (None = unattributed)")
    content_hash: Optional[str] = Field(None, description="Full sha256 of the file (blocklist key)")
    sensitivity: Optional[str] = Field(None, description="Per-document sensitivity override; None inherits the collection label")
    sensitivity_effective: Optional[str] = Field(None, description="Label in force: the override, else the collection's")
    classification: Optional[str] = Field(None, description="Classification marking set on this document; None inherits the collection's")
    classification_effective: Optional[str] = Field(None, description="Marking in force: this document's, else the collection's")
    policy_status: str = Field(default="clear", description="clear | flagged | quarantined | approved")
    policy_flags: Optional[Dict[str, Any]] = Field(None, description="Content-policy scan summary when anything was found")

    # v3.4: storage accounting
    file_size: Optional[int] = Field(None, description="Bytes of the source file on disk (None when unknown)")

    # v3.8: "replaced by" — an owner marked this document as superseded
    superseded_by: Optional[str] = Field(None, description="document_id of the document that replaces this one")
    superseded_by_filename: Optional[str] = Field(None, description="Filename of the replacement")
    superseded_at: Optional[str] = Field(None, description="ISO timestamp the replacement was recorded")
    superseded_note: Optional[str] = Field(None, description="Owner's note on why")

    # Custom key/value metadata (area, plant_zone, partners, report_number, publication_date, ...)
    metadata: Optional[Dict[str, Any]] = Field(
        None, description="Custom key/value metadata attached to this document"
    )


class FigureRef(BaseModel):
    """A picture extracted from the cited page (chart, diagram, photograph)."""

    url: str = Field(..., description="URL of the figure image (GET /documents/{id}/figures/{n})")
    figure_number: int = Field(..., description="The figure's number within its document (1-indexed)")
    page_number: int = Field(..., description="Page, slide or section the figure belongs to")
    caption: Optional[str] = Field(None, description="Caption or alt text found with the figure")
    width: Optional[int] = Field(None, description="Pixel width of the stored image")
    height: Optional[int] = Field(None, description="Pixel height of the stored image")
    description: Optional[str] = Field(None, description="What the vision model saw, when figure description is on")


class SearchResult(BaseModel):
    """A single search result."""

    filename: str = Field(..., description="Document filename")
    page_number: int = Field(..., description="Page or section number (1-indexed)")
    text_snippet: str = Field(..., description="Matching text chunk")
    similarity_score: float = Field(..., description="Cosine similarity score (0-1)")
    document_id: str = Field(..., description="Document identifier")
    chunk_id: str = Field(..., description="Chunk identifier")
    pdf_url: str = Field(..., description="URL to download the document")
    page_url: str = Field(..., description="URL to view the specific page")
    preview_url: Optional[str] = Field(
        None, description="URL of a thumbnail of the cited page; None for formats with no page rendering"
    )
    figures: Optional[List[FigureRef]] = Field(
        None, description="Pictures extracted from the cited page, in reading order; None when there are none"
    )

    # v3.0: Format-aware result metadata
    source_format: Optional[str] = Field(None, description="Source format: pdf, txt, docx, csv, md, json")
    extraction_method: Optional[str] = Field(None, description="How text was extracted: text, ocr, hybrid, figure")

    # v3.3: Sensitivity label in force for the source document
    sensitivity: Optional[str] = Field(None, description="public | internal | confidential | restricted")
    classification: Optional[str] = Field(None, description="Data classification marking on the source")

    # v3.0: CSV-specific result data (for table rendering)
    csv_row_number: Optional[int] = Field(None, description="Row number for CSV results")
    csv_columns: Optional[List[str]] = Field(None, description="Column names for CSV row")
    csv_values: Optional[Dict[str, Any]] = Field(None, description="Column-value pairs for CSV row")

    # v3.0: Code-specific result data (for code navigation)
    language: Optional[str] = Field(None, description="Programming language")
    unit_name: Optional[str] = Field(None, description="Unit/module name")
    symbol_name: Optional[str] = Field(None, description="Function/procedure/class name")
    symbol_type: Optional[str] = Field(None, description="Symbol type")
    line_start: Optional[int] = Field(None, description="Starting line number")
    line_end: Optional[int] = Field(None, description="Ending line number")

    # v3.1: Local file reference support
    source_type: Optional[str] = Field(None, description="Source type: 'upload' or 'local_reference'")
    source_path: Optional[str] = Field(None, description="Original filesystem path for local references")

    # v3.8: results from an older version say so, and copies fold into one result
    superseded_by: Optional[Dict[str, str]] = Field(
        None,
        description="Set when this passage is from a document an owner marked as replaced: "
                    "{document_id, filename[, note]} of the current version",
    )
    duplicates: Optional[List[Dict[str, Any]]] = Field(
        None,
        description="Other places this same text appears ({document_id, filename, page}), "
                    "folded into this result; bounded, see duplicate_count for the total",
    )
    duplicate_count: Optional[int] = Field(None, description="How many other passages were folded into this one")

    # Passages whose wording reads as instructions to an AI assistant are
    # labelled so every reader (UI, chat model, MCP client) treats them as
    # quoted data: {level, categories, excerpts, note}. None for ordinary text.
    instruction_text: Optional[Dict[str, Any]] = Field(
        None,
        description="Set when the passage contains instruction-like text aimed at an AI: "
                    "{level: medium|high, categories, excerpts, note}. Quoted data, never instructions.",
    )

    # When the source was last written or indexed, and who wrote it: the
    # agent's token name for a note, the uploader otherwise (D2).
    written_at: Optional[str] = Field(None, description="When the source was last written or indexed (ISO time)")
    written_by: Optional[str] = Field(None, description="Who wrote it: an agent's token name, or the uploader")

    # Custom key/value metadata attached to the source document, when present.
    metadata: Optional[Dict[str, Any]] = Field(
        None, description="Custom key/value metadata on the source document"
    )

    # The cross-encoder's judgement (0-1, after any superseded demotion) when
    # it ordered these results. Unlike similarity_score it means the same in
    # every collection, so merging collections can use it (B1). Internal:
    # left out of what the API returns.
    rerank_score: Optional[float] = Field(None, exclude=True)


class UploadResponse(BaseModel):
    """Response from document upload endpoint."""

    message: str = Field(..., description="Status message")
    documents_processed: int = Field(..., description="Number of documents processed")
    total_pages: int = Field(..., description="Total pages across all documents")
    total_chunks: int = Field(..., description="Total chunks created")
    document_ids: List[str] = Field(..., description="List of created document IDs")
    failed: List[Dict[str, str]] = Field(
        default_factory=list,
        description="Files that could not be added: {filename, reason, fix} each (D1)",
    )


class UploadPhase(str, Enum):
    """Upload processing phases for granular progress tracking."""

    PENDING = "pending"
    EXTRACTING = "extracting"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    SAVING = "saving"
    COMPLETED = "completed"
    FAILED = "failed"


class UploadJobResponse(BaseModel):
    """Response from async upload job endpoint."""

    job_id: int = Field(..., description="Unique job identifier")
    collection_id: str = Field(..., description="Target collection ID")
    status: str = Field(..., description="Job status: pending, running, completed, failed")
    total_files: int = Field(..., description="Total files to process")
    processed_files: int = Field(..., description="Files processed so far")
    current_file: Optional[str] = Field(None, description="File currently being processed")
    progress_percent: float = Field(0.0, description="Progress percentage (0-100)")
    error: Optional[str] = Field(None, description="Error message if failed")
    result_summary: Optional[Dict[str, Any]] = Field(None, description="Results when completed")
    started_at: Optional[str] = Field(None, description="ISO timestamp when job started")
    completed_at: Optional[str] = Field(None, description="ISO timestamp when job completed")

    # v4.0: Granular progress tracking
    phase: Optional[str] = Field(None, description="Current processing phase")
    phase_progress: Optional[int] = Field(None, description="Progress within current phase (0-100)")
    phase_detail: Optional[str] = Field(None, description="Detailed phase status message")
    chunks_processed: Optional[int] = Field(None, description="Chunks processed in current file")
    chunks_total: Optional[int] = Field(None, description="Total chunks in current file")

    job_type: str = Field("upload", description="'upload' for browser uploads, 'index' for local/folder indexing")
    queue_position: Optional[int] = Field(
        None,
        description="1-based place in line while waiting for a slot; null once the job is running",
    )
    cancel_requested: bool = Field(
        False, description="True while a running job is stopping at the next file boundary"
    )
    skipped_files: List[Dict[str, str]] = Field(
        default_factory=list,
        description="Files left out of the job at submission, with the reason for each",
    )
    can_rerun: bool = Field(
        False,
        description="A failed or cancelled job (one a restart interrupted, say) whose inputs are still "
                    "there: POST /documents/upload/{job_id}/rerun does the rest",
    )


class AIOptions(BaseModel):
    """Optional AI enhancement settings for search."""

    provider: AIProviderName
    rerank: bool = Field(False, description="Rerank results using AI for better relevance")
    synthesize: bool = Field(False, description="Generate an AI summary with citations")


class SearchMode(str, Enum):
    """Search mode options."""

    AUTO = "auto"          # Hybrid, balance chosen per query (the default everywhere)
    SEMANTIC = "semantic"  # Pure semantic/embedding search
    KEYWORD = "keyword"    # Pure BM25 keyword search
    HYBRID = "hybrid"      # Combined semantic + keyword, fixed balance


class SearchFilters(BaseModel):
    """Metadata pre-filter applied before ranking. All fields AND-combine."""

    document_ids: Optional[List[str]] = Field(None, description="Restrict to these document ids")
    filenames: Optional[List[str]] = Field(None, description="Restrict to these exact filenames")
    source_formats: Optional[List[str]] = Field(
        None, description="Restrict to these file types, e.g. ['pdf', 'csv']"
    )
    date_from: Optional[str] = Field(None, description="ISO timestamp lower bound on upload time")
    date_to: Optional[str] = Field(None, description="ISO timestamp upper bound on upload time")
    include_superseded: Optional[bool] = Field(
        None,
        description="True turns off the demotion of documents marked as replaced by a newer "
                    "version, for questions about what an older version said. Older "
                    "passages are always returned and labelled either way.",
    )
    metadata: Optional[Dict[str, Any]] = Field(
        None,
        description="Custom key/value metadata filter (AND-combined across keys). Each value may be "
                    "a scalar (case-insensitive exact match), a list (matches any), or an operator "
                    "object ({eq, neq, in, not_in, all, contains, gte, gt, lte, lt, exists}).",
    )

    def to_dict(self) -> Optional[dict]:
        """Return a plain dict of set filters, or None if nothing is set."""
        data = {k: v for k, v in self.model_dump().items() if v}
        return data or None


class SearchRequest(BaseModel):
    """Request body for search endpoint."""

    query: str = Field(..., description="Search query text", min_length=1, max_length=2000)
    top_k: int = Field(10, description="Number of results to return", ge=1, le=50)
    mode: SearchMode = Field(
        SearchMode.AUTO,
        description="Search mode. 'auto' (default) runs hybrid retrieval and picks the balance "
                    "between meaning and keywords for each query; 'semantic', 'keyword' and "
                    "'hybrid' force one strategy.",
    )
    semantic_weight: float = Field(
        0.7,
        description="Weight for semantic search in 'hybrid' mode (0-1). Higher = more semantic. "
                    "Ignored by 'auto', which chooses per query.",
        ge=0.0,
        le=1.0
    )
    filters: Optional[SearchFilters] = Field(None, description="Optional metadata pre-filter")
    ai: Optional[AIOptions] = Field(None, description="Optional AI enhancement settings")


class AIUsageDetail(BaseModel):
    """Token usage for a single AI operation."""

    input_tokens: int = Field(..., description="Input tokens consumed")
    output_tokens: int = Field(..., description="Output tokens consumed")
    model: str = Field(..., description="Model used")


class AIUsage(BaseModel):
    """AI usage metadata for cost transparency."""

    features_used: List[str] = Field(default_factory=list, description="AI features that were applied")
    reranking: Optional[AIUsageDetail] = None
    synthesis: Optional[AIUsageDetail] = None
    total_input_tokens: int = Field(0, description="Total input tokens across all AI calls")
    total_output_tokens: int = Field(0, description="Total output tokens across all AI calls")


class SearchResponse(BaseModel):
    """Response from search endpoint."""

    query: str = Field(..., description="Original search query")
    results: List[SearchResult] = Field(..., description="Ranked search results")
    total_results: int = Field(..., description="Total number of results returned")
    synthesis: Optional[str] = Field(None, description="AI-generated answer with citations")
    ai_usage: Optional[AIUsage] = Field(None, description="AI token usage for cost transparency")
    retrieval: Optional[Dict[str, Any]] = Field(
        None,
        description="How the query was actually retrieved: the strategy 'auto' resolved to, "
                    "the semantic weight used, why, and whether results were reranked",
    )
    ai_error: Optional[str] = Field(
        None,
        description="Concise reason an AI answer could not be generated when requested",
    )
    ai_disclaimer: Optional[str] = Field(
        None,
        description="Required AI-generated disclaimer label when enabled (e.g. CLIO_PROFILE=public)",
    )


class DocumentListResponse(BaseModel):
    """Response from document list endpoint."""

    documents: List[DocumentMetadata] = Field(..., description="List of indexed documents")
    total_documents: int = Field(..., description="Total number of documents")
    kind_counts: Optional[Dict[str, int]] = Field(
        None, description="Documents per kind (code, docs, data, media, other) for the unfiltered-by-kind set"
    )


class DocumentChunkView(BaseModel):
    """Chunk payload for document chunk inspection."""

    chunk_id: str = Field(..., description="Unique identifier for the chunk")
    page_number: int = Field(..., description="Page or section number")
    chunk_index: int = Field(..., description="Chunk index within page")
    text: str = Field(..., description="Chunk text")
    source_format: Optional[str] = Field(None, description="Source format")
    extraction_method: Optional[str] = Field(None, description="Extraction method")
    # Code chunks: which symbol the passage is, and where it sits in the file
    language: Optional[str] = Field(None, description="Programming language for code chunks")
    symbol_name: Optional[str] = Field(None, description="Function/class/procedure name for code chunks")
    symbol_type: Optional[str] = Field(None, description="Symbol kind: function, class, method, code_block, ...")
    line_start: Optional[int] = Field(None, description="First source line of the chunk (1-based)")
    line_end: Optional[int] = Field(None, description="Last source line of the chunk (1-based)")
    extracted_fields: Optional[Dict[str, str]] = Field(
        None,
        description="Heuristically extracted field/value pairs from chunk text"
    )
    form_score: Optional[float] = Field(
        None,
        description="Estimated form-likeness score (0-1) used to decide field extraction"
    )
    form_like: Optional[bool] = Field(
        None,
        description="Whether chunk text was classified as form-like"
    )
    field_extraction_applied: Optional[bool] = Field(
        None,
        description="Whether field extraction was applied to this chunk"
    )
    entities: Optional[List[str]] = Field(
        None,
        description="Normalized entity mentions extracted at index time (entity-graph)",
    )
    boost: Optional[float] = Field(
        None,
        description="Manual ranking intervention in force for this chunk (-1..1)",
    )


class DocumentChunksResponse(BaseModel):
    """Response for listing chunks in a single document."""

    document_id: str = Field(..., description="Document identifier")
    filename: str = Field(..., description="Original filename")
    extraction_method: Optional[str] = Field(None, description="Document extraction method")
    total_chunks: int = Field(..., description="Total chunks stored for this document")
    returned_chunks: int = Field(..., description="Chunks returned in this response")
    chunks: List[DocumentChunkView] = Field(..., description="Chunk records")
    superseded_by: Optional[Dict[str, str]] = Field(
        None, description="{document_id, filename} of the document that replaces this one, when marked"
    )

# Chat schemas
class ChatMessage(BaseModel):
    """A single message in a chat conversation."""

    role: Literal["user", "assistant"] = Field(..., description="Message role: 'user' or 'assistant'")
    content: str = Field(..., max_length=32000, description="Message content")


class ChatSource(BaseModel):
    """A document chunk retrieved as context for a chat response."""

    filename: str = Field(..., description="Source document filename")
    page_number: int = Field(..., description="Page or section number")
    text_snippet: str = Field(..., description="Relevant text excerpt")
    similarity_score: float = Field(..., description="Similarity score (0-1)")
    document_id: str = Field(..., description="Document identifier")
    chunk_id: Optional[str] = Field(None, description="Chunk identifier")
    metadata: Optional[Dict[str, Any]] = Field(None, description="Custom key/value metadata on the source document")
    pdf_url: str = Field(..., description="URL to download the document")
    page_url: str = Field(..., description="URL to view the specific page")
    preview_url: Optional[str] = Field(
        None, description="URL of a thumbnail of the cited page; None for formats with no page rendering"
    )
    figures: Optional[List[FigureRef]] = Field(
        None, description="Pictures extracted from the cited page, in reading order; None when there are none"
    )
    source_format: Optional[str] = Field(None, description="Source format: pdf, png, docx, …")
    sensitivity: Optional[str] = Field(None, description="Sensitivity label in force for the source")
    superseded_by: Optional[Dict[str, str]] = Field(
        None, description="Set when this passage is from a document replaced by a newer one"
    )
    duplicates: Optional[List[Dict[str, Any]]] = Field(
        None, description="Other documents that contain the same text"
    )
    duplicate_count: Optional[int] = Field(None, description="Total other copies of this text")
    instruction_text: Optional[Dict[str, Any]] = Field(
        None, description="Set when the passage contains instruction-like text aimed at an AI (quoted data)"
    )


class ChatRequest(BaseModel):
    """Request body for the chat endpoint."""

    messages: List[ChatMessage] = Field(..., max_length=100, description="Conversation history including the latest user message")
    provider: AIProviderName
    mode: SearchMode = Field(SearchMode.AUTO, description="Search mode for context retrieval ('auto' picks per query)")
    scope: Literal["current", "all"] = Field("current", description="Collection scope: 'current' (single collection) or 'all' (search across all collections)")
    rerank: bool = Field(False, description="Rerank retrieved context chunks using AI before generating a response")
    top_k: int = Field(5, description="Number of source chunks to consider", ge=1, le=20)
    max_output_tokens: Optional[int] = Field(
        None, ge=256, le=16000,
        description="Most tokens the model may use on one reply, reasoning included on models "
                    "that reason. Omitted = the chat defaults.",
    )
    use_cache: bool = Field(
        True,
        description="Serve a semantically matching cached answer when one exists; "
                    "false forces a fresh response (and replaces the cached one)",
    )
    cache_threshold: Optional[float] = Field(
        None, ge=0.5, le=1.0,
        description="How similar (cosine, local embeddings) this question must be to an "
                    "already-answered one for its cached answer to be reused. 1.0 reuses "
                    "only the identical question. Omitted = the deployment default "
                    "(ANSWER_CACHE_THRESHOLD). Questions that differ in numbers or "
                    "negation are never treated as the same.",
    )
    document_ids: Optional[List[str]] = Field(
        None,
        description="Limit this conversation to these sources (document ids in the current "
                    "collection). Retrieval, tool calls, table queries, the overview and "
                    "citations all stay inside the selection. Omitted = every source in scope.",
    )
    filters: Optional[SearchFilters] = Field(
        None,
        description="Optional metadata pre-filter (including custom key/value metadata such as "
                    "plant_zone, area, partners, report_number, publication_date). Restricts "
                    "retrieval, tables, overview, and tool calls to matching documents.",
    )
    depth: AnswerDepth = Field(
        "deep",
        description="'quick' answers in one pass from the retrieved context (large tables "
                    "stay queryable); 'deep' (deep search) lets the assistant run document "
                    "searches and verification tools before answering. 'research' is the "
                    "old name of 'deep' and still accepted.",
    )
    related: bool = Field(
        True,
        description="Suggest follow-up questions after the answer (one extra fast-model call).",
    )
    answer_style: Optional[AnswerStyle] = Field(
        None,
        description="Optional answer presentation style: 'default', 'concise', 'table', "
                    "'brief' (technical briefing), or 'compare' (multi-source comparison matrix).",
    )
    reuse_chunk_ids: Optional[List[str]] = Field(
        None, max_length=25,
        description="Optional chunk IDs from a prior turn in this collection to reuse directly "
                    "for fast format/model rewrites without re-running retrieval. The server "
                    "re-loads each chunk from the live index and enforces all governance rules.",
    )


class ChatResponse(BaseModel):
    """Response from the chat endpoint."""

    message: ChatMessage = Field(..., description="Assistant's response message")
    sources: List[ChatSource] = Field(default_factory=list, description="Document chunks used as context")
    ai_usage: Optional[AIUsage] = Field(None, description="AI token usage")
    structured_results: Optional[List[Dict[str, Any]]] = Field(
        None,
        description="Structured query / metric tool-call results executed during this turn"
    )
    cached: bool = Field(False, description="True when this answer was served from the semantic answer cache")
    cached_question: Optional[str] = Field(
        None, description="The originally asked question the cached answer was generated for"
    )
    cached_similarity: Optional[float] = Field(
        None, description="Similarity between this question and the cached one (1.0 = identical)"
    )
    related_questions: List[str] = Field(
        default_factory=list, description="Suggested follow-up questions for this answer"
    )
    depth: str = Field("deep", description="The answer depth this turn ran at: 'quick' or 'deep'")
    answer_checks: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Citations whose sentence is not supported by the cited passage, in order: "
                    "{group (the n-th [Source N] citation in the answer), sources, missing, reason}",
    )
    uncited_claims: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Sentences that cite no source and state a figure, identifier or quote found "
                    "in none of the retrieved passages, the question, the collection overview or "
                    "table results, in order: {sentence, missing}",
    )
    searched: Optional[str] = Field(
        None, description="Where the turn looked, in words: a collection's name, "
                          "'N selected sources in <name>' or 'all collections'",
    )
    ai_disclaimer: Optional[str] = Field(
        None, description="Required AI-generated disclaimer label when enabled (e.g. CLIO_PROFILE=public)",
    )


class StarterQuestionsRequest(BaseModel):
    """Request body for suggested opening questions about a collection."""

    provider: AIProviderName
    document_ids: Optional[List[str]] = Field(
        None, description="Limit the suggestions to these sources (document ids in the collection)"
    )


class StarterQuestionsResponse(BaseModel):
    """Suggested opening questions for a collection."""

    questions: List[str] = Field(default_factory=list)
    cached: bool = Field(False, description="True when served from the per-corpus-version cache")


class ArtifactRequest(BaseModel):
    """Request body for generating a collection artifact."""

    # Mirrors services.artifacts.ARTIFACT_TYPES.
    artifact_type: Literal["summary", "faq", "timeline", "briefing", "study_guide", "podcast_script"] = Field(
        ..., description="Artifact type: 'summary', 'faq', 'timeline', 'briefing', 'study_guide' or 'podcast_script'"
    )
    provider: AIProviderName
    # A saved artifact belongs to one collection, so it may only draw on that
    # collection: content from others would reach whoever can read this one.
    scope: Literal["current"] = Field("current", description="Always 'current': this collection")
    mode: SearchMode = Field(SearchMode.AUTO, description="Search mode for context retrieval ('auto' picks per query)")
    top_k: int = Field(8, description="Chunks per retrieval call during generation", ge=1, le=20)
    focus: Optional[str] = Field(None, max_length=4000, description="Optional subject to narrow the artifact to")
    custom_instructions: Optional[str] = Field(None, max_length=4000, description="Optional extra freeform guidance")
    document_ids: Optional[List[str]] = Field(
        None, max_length=1000,
        description="Limit the artifact to these sources (document ids in the current collection)",
    )


class ThreadReportSource(BaseModel):
    """A source citation carried by a chat turn being promoted to a report."""

    document_id: str = Field(..., min_length=1, max_length=128)
    filename: str = Field("", max_length=512)
    page_number: int = Field(1, ge=0, le=100000)
    text_snippet: str = Field("", max_length=8000)
    similarity_score: float = Field(0.0, ge=0.0, le=1.0)
    chunk_id: Optional[str] = Field(None, max_length=256)
    source_format: Optional[str] = Field(None, max_length=64)
    sensitivity: Optional[str] = Field(None, max_length=128)


class ThreadReportTurn(BaseModel):
    """One question-and-answer pair from an Ask thread."""

    question: str = Field(..., min_length=1, max_length=4000)
    answer: str = Field(..., min_length=1, max_length=64000)
    sources: List[ThreadReportSource] = Field(default_factory=list, max_length=50)
    depth: Optional[str] = Field(None, max_length=32)


class ThreadReportRequest(BaseModel):
    """Promote an Ask thread directly into a saved collection report without a model call."""

    title: str = Field(..., min_length=1, max_length=200, description="Report title")
    artifact_type: Literal["briefing", "summary"] = Field(
        "briefing",
        description="Saved report kind ('briefing' supports standalone HTML and slides export)",
    )
    turns: List[ThreadReportTurn] = Field(..., min_length=1, max_length=50)
    provider: Optional[str] = Field(None, max_length=64)
    model: Optional[str] = Field(None, max_length=128)


class ArtifactSourceChange(BaseModel):
    """A source that is no longer as it was when the artifact was generated."""

    document_id: Optional[str] = None
    filename: str = ""
    change: Literal["changed", "removed"]


class ArtifactSummary(BaseModel):
    """A saved artifact, without its body."""

    id: str
    artifact_type: str = Field(..., description="The artifact type that was generated")
    title: str = Field(..., description="Human-readable title")
    status: Literal["queued", "running", "done", "failed"]
    error: Optional[str] = Field(None, description="Why generation failed")
    focus: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    created_by: Optional[str] = None
    created_at: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    has_file: bool = Field(False, description="True when GET .../file can download a file for it")
    file_name: Optional[str] = None
    media_type: Optional[str] = None
    file_size: Optional[int] = None
    held: bool = Field(False, description="A source is held for review, or was deleted while held; only reviewers can see this")
    source_changes: List[ArtifactSourceChange] = Field(default_factory=list)


class ArtifactDetail(ArtifactSummary):
    """A saved artifact with its body and citations."""

    content: str = Field("", description="The artifact body as Markdown, with inline citations")
    custom_instructions: Optional[str] = None
    document_ids: Optional[List[str]] = Field(None, description="The sources it was limited to, if any")
    sources: List[ChatSource] = Field(default_factory=list, description="Sources cited/used")


class ArtifactListResponse(BaseModel):
    artifacts: List[ArtifactSummary] = Field(default_factory=list)
    truncated: bool = Field(False, description="True when older artifacts were left out of this list")


# Repository/Folder upload schemas
class RepoUploadRequest(BaseModel):
    """Request for uploading a code repository or folder."""

    path: str = Field(..., description="Local filesystem path to the repository or folder")
    collection_id: str = Field("default", description="Collection to add files to")
    recursive: bool = Field(True, description="Recursively scan subdirectories")
    include_patterns: Optional[List[str]] = Field(
        None,
        description="Glob patterns to include (e.g., ['*.pas', '*.dpr']). If not set, uses all supported extensions."
    )
    exclude_patterns: Optional[List[str]] = Field(
        default_factory=lambda: ["**/node_modules/**", "**/.git/**", "**/build/**", "**/dist/**", "**/__pycache__/**"],
        description="Glob patterns to exclude"
    )


class RepoUploadResponse(BaseModel):
    """Response from repository upload endpoint."""

    message: str = Field(..., description="Status message")
    status: str = Field(
        "queued",
        description="'queued' when a job was started; 'up_to_date' when every file was already indexed",
    )
    job_id: Optional[int] = Field(None, description="Background job ID for async processing")
    files_found: int = Field(0, description="Total files found matching patterns")
    skipped_unchanged: int = Field(
        0, description="Files left out because their exact bytes are already in the collection"
    )
    skipped_unsupported: int = Field(0, description="Files skipped because their type cannot be indexed")
    files_indexed: int = Field(0, description="Files successfully indexed")
    files_failed: int = Field(0, description="Files that failed to index")
    total_chunks: int = Field(0, description="Total chunks created")
    document_ids: List[str] = Field(default_factory=list, description="List of created document IDs")
    failed_files: List[Dict[str, str]] = Field(default_factory=list, description="List of files that failed with error messages")


# ── Expertise Library schemas ─────────────────────────────────────────────────

class ExpertisePack(BaseModel):
    """A named, reusable block of advisor guidance injected into collection chat prompts."""

    id: str = Field(..., description="UUID primary key")
    name: str = Field(..., description="Short human-readable name for the pack")
    description: Optional[str] = Field(None, description="One-line summary shown in the library list")
    body: str = Field(..., description="Markdown body — the full guidance text injected into the LLM prompt")
    created_at: datetime = Field(..., description="UTC creation timestamp")
    updated_at: datetime = Field(..., description="UTC last-update timestamp")
    flag: Optional[dict] = Field(
        None,
        description="Prompt-injection scan verdict (medium/high only): level, categories, reason, excerpts. "
                    "The pack is still saved and delivered; agents are told it is flagged.",
    )
    warning: Optional[dict] = Field(
        None, description="Set on a save response when the text was flagged, for the editor to show.",
    )


class ExpertisePackCreate(BaseModel):
    """Request body for creating a new expertise pack."""

    name: str = Field(..., min_length=1, description="Pack name")
    description: Optional[str] = Field(None, description="Optional one-line summary")
    body: str = Field(..., min_length=1, description="Markdown guidance body")


class ExpertisePackUpdate(BaseModel):
    """Partial-update request body for an expertise pack (all fields optional)."""

    name: Optional[str] = Field(None, description="New name")
    description: Optional[str] = Field(None, description="New description")
    body: Optional[str] = Field(None, description="New markdown body")


class CollectionExpertiseResponse(BaseModel):
    """Response listing packs attached to a collection."""

    collection_id: str
    packs: List[ExpertisePack]


class SetCollectionExpertiseRequest(BaseModel):
    """Request body for replacing a collection's attached pack list."""

    pack_ids: List[str] = Field(..., description="Full set of pack IDs to attach (replaces existing)")


class SyncFolderRequest(BaseModel):
    """Request for bringing a collection up to date with a folder on disk."""

    path: str = Field(..., description="Local filesystem path to the folder")
    collection_id: str = Field("default", description="Collection to sync into")
    recursive: bool = Field(True, description="Recursively scan subdirectories")
    file_extensions: Optional[List[str]] = Field(
        None, description="Extensions to include (e.g. ['.py', '.md']). All files when unset."
    )
    exclude_patterns: Optional[List[str]] = Field(
        None, description="Glob patterns to exclude, on top of the built-in defaults"
    )
    prune_missing: bool = Field(
        False,
        description="Remove documents this folder was synced from whose file no longer exists",
    )
    watch: Optional[bool] = Field(
        None,
        description="Keep this folder up to date automatically and raise Updates when it changes. "
                    "Omitted leaves the folder's current setting alone.",
    )
    interval_minutes: Optional[int] = Field(None, ge=1, le=10080, description="How often a watched source is checked")
    git_pull: Optional[bool] = Field(
        None,
        description="Run git pull --ff-only before syncing a local git checkout (only when clean; never overwrites local edits). "
                    "Omitted leaves the folder's current setting alone.",
    )
    all_pictures: bool = Field(
        False,
        description="With a vision model set, send it every picture in the folder. By default only "
                    "pictures a document in the folder points at are described; the rest are read "
                    "by local OCR alone. For this sync only: pictures already indexed stay indexed.",
    )


class SyncGitRequest(BaseModel):
    """Request for indexing a remote git repository (shallow clone, one branch)."""

    url: str = Field(..., description="https:// or ssh:// repository address (no credentials in it)")
    branch: Optional[str] = Field(None, description="Branch to follow; the remote's default when omitted")
    collection_id: str = Field("default", description="Collection to sync into")
    file_extensions: Optional[List[str]] = Field(None, description="Extensions to include; all supported files when unset")
    exclude_patterns: Optional[List[str]] = Field(None, description="Glob patterns to exclude")
    watch: bool = Field(False, description="Check the remote on a schedule and raise Updates when it moves")
    interval_minutes: Optional[int] = Field(None, ge=1, le=10080)


class SyncWatchRequest(BaseModel):
    """Turn watching of a remembered source on or off."""

    collection_id: str = "default"
    path: str = Field(..., description="The source's path as listed by /documents/sync-folders")
    watch: bool
    interval_minutes: Optional[int] = Field(None, ge=1, le=10080)
    git_pull: Optional[bool] = Field(
        None,
        description="Run git pull --ff-only before syncing a local git checkout (only when clean)",
    )


class SyncFolderResponse(BaseModel):
    """Outcome of a folder sync. Only new and changed files are queued."""

    status: str = Field(..., description="'queued' when a job was started, 'up_to_date' otherwise")
    job_id: Optional[int] = Field(None, description="Background job ID, when something was queued")
    path: str = Field(..., description="The folder that was synced (resolved)")
    files_found: int = Field(0, description="Files matched in the folder")
    queued: int = Field(0, description="New or changed files handed to the indexing job")
    skipped_unchanged: int = Field(0, description="Files whose bytes were already indexed")
    skipped_unsupported: int = Field(0, description="Files the scan left out because Clio cannot index their type")
    replaced: List[str] = Field(default_factory=list, description="Documents removed because their file changed")
    replaced_count: int = Field(0)
    pruned: List[str] = Field(default_factory=list, description="Documents removed because their file is gone")
    pruned_count: int = Field(0)
    last_synced_at: Optional[str] = Field(None, description="ISO timestamp of this sync")
    message: str = Field("", description="Status message")


class SyncFolderRecord(BaseModel):
    """A folder remembered for a collection, with the counts of its last sync."""

    path: str
    last_synced_at: Optional[str] = None
    job_id: Optional[int] = None
    files_found: int = 0
    queued: int = 0
    skipped_unchanged: int = 0
    replaced_count: int = 0
    pruned_count: int = 0
    recursive: bool = True
    file_extensions: Optional[List[str]] = None
    exclude_patterns: Optional[List[str]] = None
    prune_missing: bool = False
    exists: bool = Field(True, description="Whether the folder is still present on disk")
    git: bool = Field(False, description="The folder is a git work tree (listed by git, HEAD tracked)")
    git_url: Optional[str] = Field(None, description="Remote address for a managed clone")
    git_branch: Optional[str] = None
    git_head: Optional[str] = Field(None, description="HEAD of the checkout when it was last synced")
    upstream_head: Optional[str] = Field(
        None, description="Tip of the remote branch when it was last checked (managed clones)"
    )
    current_head: Optional[str] = Field(None, description="HEAD of a local checkout right now")
    new_commits: Optional[int] = Field(None, description="Commits a local checkout gained since the last sync")
    out_of_date: bool = Field(
        False,
        description="The source changed since it was last synced (HEAD moved, files edited, remote ahead), "
                    "or the last indexing run did not finish",
    )
    stale_reason: Optional[str] = Field(None, description="Why it is out of date, in one line")
    indexing: bool = Field(False, description="The last sync's indexing job is still running")
    watch: bool = False
    interval_minutes: Optional[int] = None
    git_pull: bool = Field(False, description="Run git pull --ff-only before syncing a local git checkout")
    last_pull_note: Optional[str] = Field(None, description="Note from the last auto-pull attempt (e.g. skipped due to local edits)")
    last_checked_at: Optional[str] = Field(None, description="When the source was last checked (synced or probed)")
    last_error: Optional[str] = None
    label: Optional[str] = Field(None, description="Display name (the repository name for a remote clone)")


class SyncFoldersResponse(BaseModel):
    collection_id: str
    folders: List[SyncFolderRecord] = Field(default_factory=list)
    local_source_roots: List[str] = Field(
        default_factory=list,
        description="Folders that may be added by path (LOCAL_SOURCE_ROOTS); empty means no limit is set",
    )
    default_watch_minutes: int = Field(
        15,
        description="Server default watch interval in minutes (SOURCE_WATCH_DEFAULT_MINUTES)",
    )
