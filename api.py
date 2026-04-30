from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from dotenv import load_dotenv

from agent import run_agent

load_dotenv()

app = FastAPI()


class RunRequest(BaseModel):
    input: str


class RunResponse(BaseModel):
    output: str
    status: str


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/run", response_model=RunResponse)
async def run(request: RunRequest):
    try:
        result = await run_agent(request.input)
        return RunResponse(output=result, status="success")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
