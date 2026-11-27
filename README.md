# Zamp Invoice Intelligence

A single-entry-point Streamlit application for AI-assisted invoice extraction and purchase-order validation. It accepts real PDFs, makes the execution trace visible, and keeps final decisions deterministic in Python.

## Run locally

```bash
pip install -r requirements.txt
streamlit run app.py
```

Without secrets the app clearly runs in **Local demo (session only)** mode. It does not use SQLite or a local persistent database. Add the values in `.streamlit/secrets.toml.example` to Streamlit Community Cloud secrets (or environment variables locally) to enable OpenAI extraction and Supabase persistence. Run `supabase_schema.sql` in the Supabase SQL editor first.

## Demonstration

Use **Process invoice** and choose Happy path, Duplicate invoice, Amount mismatch, Missing information, or Unapproved vendor. The **Test scenarios** page also runs each required edge case and shows expected-versus-actual behavior.

## Deployment

Create a GitHub repository, push this folder, then choose the repository and `app.py` in Streamlit Community Cloud. Add `OPENAI_API_KEY`, `OPENAI_MODEL`, `SUPABASE_URL`, and `SUPABASE_KEY` under App settings > Secrets. The app is deployment-ready, but this workspace does not have authenticated GitHub or Streamlit Cloud access, so no public URL is claimed here.
