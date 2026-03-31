# LexiScan Enterprise (Enterprise Knowledge Assistant)

LexiScan Enterprise is a robust Retrieval-Augmented Generation (RAG) platform designed to ingest, process, and query large PDF documents securely. It features role-based access control, ensuring users only access information relevant to their department.

## Architecture & Tech Stack

This project is built using a modern, scalable architecture:

- **Frontend**: Next.js 14, React, Tailwind CSS, Lucide Icons.
- **Backend API**: FastAPI (Python 3.11).
- **Vector Database**: Qdrant (Hybrid Search using Dense and Sparse Vectors).
- **Background Processing**: Celery & Redis for asynchronous PDF parsing and embedding.
- **Relational Database**: SQLite (via SQLAlchemy) for persistent Chat History and Session Management.
- **AI Models**: 
  - Embeddings: `nomic-embed-text`
  - LLM: `gemma2:2b` (via Local Ollama)
  - Sparse Vectors: `prithivida/Splade_PP_en_v1` (FastEmbed)

## Features Implemented Thus Far

1. **Role-Based Authentication**: Secure login system with JWT tokens. Test accounts include `admin/admin`, `hr/hr`, and `user/user`.
2. **Asynchronous Document Processing**: Uploaded PDFs are sent to a background Celery worker via Redis. The UI polls the backend for real-time progress updates without blocking the main thread.
3. **Hybrid Search (SPLADE + Dense)**: Queries use both exact keyword matching (Sparse SPLADE vectors) and semantic meaning (Dense vectors) fused with Reciprocal Rank Fusion (RRF) in Qdrant for highly accurate retrieval.
4. **Persistent Chat Sessions**: Chat histories are saved in SQLite. Users can view past sessions in the sidebar, click them to reload the context, and continue previous conversations seamlessly.
5. **Document Management**: Users can view and delete their uploaded documents from the sidebar. Deleting a document instantly wipes its embeddings from the vector database.
6. **Dockerized Deployment**: The entire stack (Frontend, Backend, Celery Worker, Redis, Qdrant) is fully containerized and orchestrated via `docker-compose.yml`.

## Getting Started

To run the entire application stack:

```bash
# Ensure Docker and Docker Compose are installed
cd FirstRAG

# Build and start all services in detached mode
docker compose up -d --build
```

### Accessing the App
- **Web UI**: [http://localhost:3000](http://localhost:3000)
- **Backend API Docs**: [http://localhost:8080/docs](http://localhost:8080/docs)
- **Qdrant Dashboard**: [http://localhost:6333/dashboard](http://localhost:6333/dashboard)

### Default Test Accounts
- **Admin**: `admin` / `admin`
- **HR**: `hr` / `hr`
- **Employee**: `user` / `user`
