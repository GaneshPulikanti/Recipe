import os
import json
import threading
from datetime import datetime
from typing import Optional

# pyrefly: ignore [missing-import]
from fastapi import FastAPI, HTTPException
# pyrefly: ignore [missing-import]
from fastapi.concurrency import run_in_threadpool
# pyrefly: ignore [missing-import]
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from recipe import create_recipegpt_chain

app = FastAPI(title="RecipeGPT API")

# Setup CORS to allow React frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # In production, restrict this to frontend URL
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RECENTS_DIR = os.path.join(BASE_DIR, "recents")
os.makedirs(RECENTS_DIR, exist_ok=True)

# Global chain state protected by locks
qa_chain = None
_init_error: Optional[str] = None
_init_lock = threading.Lock()
_exec_lock = threading.Lock()


class ChatRequest(BaseModel):
    message: str
    chat_id: Optional[str] = None


class ChatResponse(BaseModel):
    answer: str
    chat_id: str


@app.get("/")
async def root():
    return {
        "status": "ok" if _init_error is None else "error",
        "service": "RecipeGPT API",
        "version": "1.0.0",
        "docs": "/docs",
        "chain_ready": qa_chain is not None,
    }


@app.on_event("startup")
def startup_event():
    global qa_chain, _init_error
    print("Initializing RecipeGPT Chain...")
    with _init_lock:
        try:
            qa_chain = create_recipegpt_chain()
            _init_error = None
            print("RecipeGPT Chain initialized successfully.")
        except Exception as e:
            _init_error = str(e)
            print(f"Error initializing chain: {e}")


def get_chain_sync():
    global qa_chain, _init_error
    if qa_chain is not None:
        return qa_chain
    with _init_lock:
        if qa_chain is not None:
            return qa_chain
        try:
            qa_chain = create_recipegpt_chain()
            _init_error = None
            return qa_chain
        except Exception as e:
            _init_error = str(e)
            raise HTTPException(status_code=500, detail=f"Chatbot failed to initialize: {e}")


def generate_chat_title(user_message: str) -> str:
    title = user_message.strip().replace("\n", " ")
    if len(title) > 40:
        title = title[:40] + "..."
    return title or "Untitled Chat"


def get_safe_chat_path(chat_id: str) -> str:
    """Validate chat_id to prevent path traversal outside RECENTS_DIR."""
    safe_name = os.path.basename(chat_id)
    if not safe_name or safe_name != chat_id or not safe_name.endswith(".json"):
        raise HTTPException(status_code=400, detail="Invalid chat_id")
    return os.path.join(RECENTS_DIR, safe_name)


def sync_memory_from_conversation(chain, conversation: list):
    """Align LangChain buffer memory with the active conversation turns."""
    chain.memory.clear()
    for turn in conversation:
        chain.memory.chat_memory.add_user_message(turn["user"])
        chain.memory.chat_memory.add_ai_message(turn["assistant"])


def process_chat_sync(message: str, chat_id: Optional[str]) -> ChatResponse:
    chain = get_chain_sync()
    existing_conversation = []
    file_path = None

    if chat_id:
        file_path = get_safe_chat_path(chat_id)
        if os.path.exists(file_path):
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            existing_conversation = data.get("conversation", [])

    with _exec_lock:
        sync_memory_from_conversation(chain, existing_conversation)
        result = chain.invoke({"question": message})
        answer = result.get("answer", "I couldn't generate a response.")

    if not chat_id:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        title = generate_chat_title(message)
        safe_title = "".join(c for c in title if c.isalnum() or c in (" ", "-", "_")).strip()
        safe_title = safe_title.replace(" ", "_") or "chat"
        chat_id = f"{timestamp}_{safe_title}.json"
        file_path = os.path.join(RECENTS_DIR, chat_id)

    conversation = existing_conversation + [{"user": message, "assistant": answer}]
    data = {
        "timestamp": datetime.now().isoformat(),
        "title": generate_chat_title(conversation[0]["user"]),
        "conversation": conversation,
    }

    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)

    return ChatResponse(answer=answer, chat_id=chat_id)


@app.post("/api/chat", response_model=ChatResponse)
async def chat_endpoint(request: ChatRequest):
    message = request.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    try:
        return await run_in_threadpool(process_chat_sync, message, request.chat_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/history")
async def get_history():
    files = []
    for filename in os.listdir(RECENTS_DIR):
        if filename.endswith(".json"):
            file_path = os.path.join(RECENTS_DIR, filename)
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                files.append({
                    "id": filename,
                    "title": data.get("title") or filename,
                    "timestamp": data.get("timestamp"),
                })
            except Exception:
                continue
    files.sort(key=lambda x: x.get("id", ""), reverse=True)
    return files


def load_chat_sync(chat_id: str) -> dict:
    file_path = get_safe_chat_path(chat_id)
    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="Chat not found")

    chain = get_chain_sync()
    with open(file_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    conversation = data.get("conversation", [])
    with _exec_lock:
        sync_memory_from_conversation(chain, conversation)

    formatted_messages = []
    for turn in conversation:
        formatted_messages.append({"role": "user", "content": turn["user"]})
        formatted_messages.append({"role": "assistant", "content": turn["assistant"]})

    return {
        "chat_id": chat_id,
        "title": data.get("title"),
        "messages": formatted_messages,
    }


@app.get("/api/chat/load")
async def load_chat(chat_id: str):
    try:
        return await run_in_threadpool(load_chat_sync, chat_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/api/chat/delete/{chat_id}")
async def delete_chat(chat_id: str):
    file_path = get_safe_chat_path(chat_id)
    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="Chat not found")
    try:
        os.remove(file_path)
        if qa_chain and qa_chain.memory:
            with _exec_lock:
                qa_chain.memory.clear()
        return {"status": "success", "message": f"Deleted chat {chat_id}"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/api/chat/clear")
async def clear_memory():
    if qa_chain and qa_chain.memory:
        with _exec_lock:
            qa_chain.memory.clear()
        return {"status": "memory cleared"}
    return {"status": "no memory to clear"}


if __name__ == "__main__":
    # pyrefly: ignore [missing-import]
    import uvicorn
    uvicorn.run("api:app", host="0.0.0.0", port=8000, reload=True)
