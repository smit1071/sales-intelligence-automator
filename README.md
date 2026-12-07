# Sales Intelligence Automator

I built this Python 3.11 prototype to help a salesperson prepare for a first conversation with a company. Enter a company name, optionally with its city or region, or enter a website URL. The app researches the company and returns a brief with an overview, its main offering, its likely customers, a B2B qualification with an explanation, three discovery questions, and links to the sources.

## Scope of this assignment

The app processes one lead at a time through a single text field. I kept CSV upload and batch processing out of the prototype so I could focus on getting the full research and analysis flow working for an individual lead. The latest successful brief stays in the current Streamlit session. Saving results across sessions is a future improvement.

## How it works

1. **Find the website.** The app uses a supplied URL directly. For a company name, it uses Tavily to find the official website, using the location when one is provided.
2. **Collect evidence.** HTTPX and BeautifulSoup read the homepage and up to two relevant pages. Playwright handles sites that need JavaScript. If the website still provides too little information, the app looks for indexed pages with Tavily.
3. **Write and validate the brief.** LangGraph controls the order of these steps. The model turns the collected evidence into a sales brief, and Pydantic checks the response before FastAPI returns it to Streamlit.

A company qualifies as B2B when the sources show that it serves businesses or commercial customers. Companies can qualify while also serving individual consumers. If the company can be verified but the sources give no evidence of business customers, the brief explains the **No** result. If the app cannot verify the company or gather enough information, it returns an error.

## Why I chose OpenAI GPT-OSS through Groq

I used OpenAI’s open-weight `gpt-oss-120b` model and called it through the Groq API using LangChain. Groq hosts and runs the model, which kept setup simple and helped keep the wait short during an interactive demo. I also chose this model because it supports structured output. The app can ask for the same fields every time and check that the response includes exactly three discovery questions. The model writes from the research the app provides, and the app attaches the source URLs it collected. [OpenAI model overview](https://openai.com/index/introducing-gpt-oss/) · [Groq structured output documentation](https://console.groq.com/docs/structured-outputs)

## Run locally on Windows

Run these commands from the project folder in PowerShell using Python 3.11.

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Create a `.env` file in the project folder and fill in your Groq and Tavily API keys.

```dotenv
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-120b
TAVILY_API_KEY=your_tavily_api_key
```

Keep the filled-in `.env` out of version control. The model ID can be changed to a compatible model available on your Groq account.

In the first PowerShell window, install headless Chromium and start FastAPI. Set `PLAYWRIGHT_BROWSERS_PATH` again if you start FastAPI from a new window.

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path (Get-Location) '.venv\playwright-browsers'
.\.venv\Scripts\python.exe -m playwright install chromium --only-shell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --port 8000
```

In a second PowerShell window, open the project folder and start Streamlit.

```powershell
.\.venv\Scripts\python.exe -m streamlit run frontend/app.py --server.address 127.0.0.1
```

Streamlit uses `http://localhost:8000/analyze`. If port 8000 is occupied, pick another port for FastAPI, such as `8002`. Set `$env:SALES_API_URL = 'http://127.0.0.1:8002/analyze'` in the Streamlit window before starting it.

## Try the demo

Open the app, enter a lead, and click **Analyze Lead**. I used these inputs to check the URL flow, company-name search, and error handling. [Streamlit app](http://127.0.0.1:8501)

| Input | Observed result |
| --- | --- |
| `https://www.houstonroofingonline.com` | Sales brief from a company website |
| `BrightPlay Turf – Artificial Turf & Landscaping, Chicago IL` | Official website discovered by name and location, followed by a sales brief |

### Sample output

![Sales Intelligence Automator showing a generated sales brief](docs/sample-output.png)

To test FastAPI directly, open Swagger, select **POST /analyze**, and send `{"lead":"https://www.houstonroofingonline.com"}`. The **GET /health** endpoint checks whether the API is running. [Swagger UI](http://127.0.0.1:8000/docs)

From the project folder, you can also test the individual components. The Playwright command uses the browser path from the setup above.

```powershell
.\.venv\Scripts\python.exe -m backend.llm
.\.venv\Scripts\python.exe -m backend.search "BrightPlay Turf – Artificial Turf & Landscaping, Chicago IL"
.\.venv\Scripts\python.exe -m backend.scraper "https://www.houstonroofingonline.com" --method beautifulsoup
.\.venv\Scripts\python.exe -m backend.scraper "https://www.houstonroofingonline.com" --method playwright
```

## What I’d add with more time

- **CSV upload** to process a list of leads and report the result for each row.
- **Application logging** to track which research step failed and how long requests took.
- **A SQL database** to store leads, briefs, and sources so users can revisit past analyses.
- **Paid LLM services** to compare quality, response time, and cost on the same leads.
- **A custom HTML and CSS frontend** for more control over the layout and design.
- **User authentication** so users can sign in and access their own saved results.
- **Docker and AWS deployment** to package the application and run it outside my local machine.
