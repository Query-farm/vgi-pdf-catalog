-- This sends the rendered invoice page to the configured provider on a cache miss.
-- Set the environment variables in the README first. For Anthropic, change
-- both PDF_CATALOG_EXTERNAL_PROVIDER and VISION below to anthropic.
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;

ATTACH 'pdf_extractor' AS invoice (
  TYPE vgi,
  LOCATION '.venv/bin/vgi-pdf-extractor-worker',
  PDF_PATH 'examples/scanned-invoice.pdf',
  VISION 'openai'
);

SELECT name, value, status, source, model, page, x0, top, x1, bottom
FROM invoice.extract_fields('Invoice number,Amount due,Supplier,Purchase order',
                            page := 1, method := 'vision')
ORDER BY name;
