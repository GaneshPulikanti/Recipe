import os
from dotenv import load_dotenv

# Document Loading
from langchain_community.document_loaders import CSVLoader
# Text Splitting
from langchain_text_splitters import RecursiveCharacterTextSplitter
# Embeddings (NEW PACKAGE)
from langchain_huggingface import HuggingFaceEmbeddings
# Vector Store
from langchain_community.vectorstores import FAISS
# Prompt Template
from langchain_core.prompts import PromptTemplate
# LLM
# pyrefly: ignore [missing-import]
from langchain_groq import ChatGroq
# Memory
from langchain_classic.memory import ConversationBufferMemory
# Chains
from langchain_classic.chains import ConversationalRetrievalChain

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Load environment variables from local .env or parent .env
load_dotenv(os.path.join(BASE_DIR, ".env"))
load_dotenv()

DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"


def create_recipegpt_chain():
    # 1. LOAD ENVIRONMENT VARIABLES
    groq_api_key = os.getenv("GROQ_API_KEY")
    if not groq_api_key:
        raise ValueError("GROQ_API_KEY not found in environment variables. Please set it in your .env file.")

    groq_model = os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL)

    # 2. CONFIGURATION
    dataset_path = os.path.join(BASE_DIR, "Dataset.csv")
    faiss_index_path = os.path.join(BASE_DIR, "faiss_index")
    recents_dir = os.path.join(BASE_DIR, "recents")
    os.makedirs(recents_dir, exist_ok=True)

    # 3. CREATE EMBEDDINGS
    print("Loading embedding model...")
    embeddings = HuggingFaceEmbeddings(
        model_name="sentence-transformers/all-MiniLM-L6-v2"
    )

    # 4. CREATE OR LOAD FAISS INDEX (only parse Dataset.csv if index files are missing)
    index_faiss = os.path.join(faiss_index_path, "index.faiss")
    index_pkl = os.path.join(faiss_index_path, "index.pkl")

    if os.path.exists(index_faiss) and os.path.exists(index_pkl):
        print("Loading existing FAISS index...")
        vector_db = FAISS.load_local(
            faiss_index_path,
            embeddings,
            allow_dangerous_deserialization=True
        )
    else:
        print("Loading recipe dataset...")
        loader = CSVLoader(dataset_path, encoding="utf-8")
        documents = loader.load()

        print("Splitting documents into chunks...")
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=500,
            chunk_overlap=50
        )
        docs = splitter.split_documents(documents)

        print("Creating FAISS index...")
        vector_db = FAISS.from_documents(docs, embeddings)
        vector_db.save_local(faiss_index_path)
        print("FAISS index saved successfully.")

    # 5. CREATE RETRIEVER
    retriever = vector_db.as_retriever(
        search_kwargs={"k": 5}
    )

    # 6. CUSTOM PROMPT
    prompt_template = """
    You are RecipeGPT AI, a professional chef.
    IMPORTANT RULES:
    1. Answer only using the provided dataset context.
    2. If the answer is not present in the dataset, say:
    "I could not find relevant information in the recipe dataset."
    3. Maintain conversation with the user.
    4. Explain recipes clearly based on user request (simple or detailed).
    5. You need to specialize in the following things:
    - Recipe Generation
    - Ingredient Suggestions
    - Meal Planning
    - Ingredient-Based Recipe Search
    6. For ingredient-based queries, identify recipes that use the mentioned ingredients.
    7. Format answers in a clean, readable way.
    Conversation History:
    {chat_history}
    Context:
    {context}
    Question:
    {question}
    Answer:
    """
    prompt = PromptTemplate(
        template=prompt_template,
        input_variables=["chat_history", "context", "question"]
    )

    # 7. LOAD GROQ MODEL
    print(f"Loading Groq model ({groq_model})...")
    llm = ChatGroq(
        model=groq_model,
        api_key=groq_api_key,
        temperature=0.2
    )

    # 8. MEMORY
    memory = ConversationBufferMemory(
        memory_key="chat_history",
        return_messages=True,
        output_key="answer"
    )

    # 9. CONVERSATIONAL RETRIEVAL CHAIN
    qa_chain = ConversationalRetrievalChain.from_llm(
        llm=llm,
        retriever=retriever,
        memory=memory,
        combine_docs_chain_kwargs={"prompt": prompt},
        return_source_documents=True,
        verbose=False
    )
    print("RecipeGPT is Ready!")
    return qa_chain


if __name__ == "__main__":
    qa_chain = create_recipegpt_chain()
    print("\n=== RecipeGPT Chatbot ===")
    print("Type 'exit' to quit\n")

    while True:
        user_input = input("You: ").strip()
        if user_input.lower() == 'exit':
            print("Goodbye!")
            break
        if not user_input:
            continue

        response = qa_chain.invoke({"question": user_input})
        print(f"RecipeGPT: {response['answer']}\n")
