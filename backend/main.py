from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .graph import analysis_graph
from .schemas import ResearchErrorResponse, ResearchRequest, SalesBrief

app = FastAPI(title="Sales Intelligence Automator", version="0.1.0")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
    detail = " ".join(error["msg"].rstrip(".") + "." for error in exc.errors())
    return JSONResponse(status_code=422, content=ResearchErrorResponse(detail=detail).model_dump())


@app.post(
    "/analyze",
    response_model=SalesBrief,
    responses={
        422: {"model": ResearchErrorResponse, "description": "Invalid lead or insufficient research"},
        502: {"model": ResearchErrorResponse, "description": "Groq analysis failed"},
        503: {"model": ResearchErrorResponse, "description": "A required service is unavailable"},
    },
)
def analyze(request: ResearchRequest) -> SalesBrief:
    result = analysis_graph.invoke({"lead": request.lead})
    if "error" in result:
        raise HTTPException(status_code=result.get("error_status", 422), detail=result["error"])
    return result["sales_brief"]
