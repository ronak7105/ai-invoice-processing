# Zamp Invoice Intelligence

A single-entry-point Streamlit application for Gemini-assisted invoice extraction and purchase-order validation. It accepts real PDFs, makes the execution trace visible, and keeps final decisions deterministic in Python.

## Run locally

```bash
pip install -r requirements.txt
streamlit run app.py
```

Without secrets, invoice processing returns **NEEDS REVIEW** and explains that Gemini is not configured; it never silently approves an invoice after an AI failure. For offline fixture testing only, set `GEMINI_DEMO_MODE=true` locally to use the explicit deterministic demo parser. The app does not use SQLite or a local persistent database. Add the values in `.streamlit/secrets.toml.example` to Streamlit Community Cloud secrets (or environment variables locally) to enable Gemini extraction and Supabase persistence. Run `supabase_schema.sql` in the Supabase SQL editor first.

The schema migration adds normalized vendor/invoice identity columns, a unique invoice identity index, PO totals, and the `finalize_invoice_result(jsonb)` RPC. The RPC locks each PO total row, rejects duplicate identities, and increments approved PO billing only after the invoice is accepted. Re-run the full SQL file when upgrading an existing deployment.

## Gemini free tier

The default model is `gemini-2.5-flash-lite`, selected because Google's current Gemini Developer API pricing lists its standard input and output as free-tier eligible. Google says rate limits are applied per project and vary by model and account; view the active RPM/TPM/RPD limits in Google AI Studio rather than assuming a fixed quota. A quota, invalid-key, network, or malformed-response error produces `NEEDS REVIEW`.

## Demonstration

Use **Process invoice** and choose Happy path, Duplicate invoice, Amount mismatch, Missing information, or Unapproved vendor. The **Test scenarios** page also runs each required edge case and shows expected-versus-actual behavior.

## Deployment

Create a GitHub repository, push this folder, then choose the repository and `app.py` in Streamlit Community Cloud. Add `GEMINI_API_KEY`, `GEMINI_MODEL`, `SUPABASE_URL`, and `SUPABASE_KEY` under App settings > Secrets. Use the Supabase publishable/anon key, never the service-role key. Delete obsolete AI-provider secrets from the app settings so the deployment has only the configuration listed above.
