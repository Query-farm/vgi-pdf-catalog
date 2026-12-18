-- Use a local Ollama vision model and compare results with Tesseract.
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;

ATTACH 'pdf_extractor' AS invoice (
  TYPE vgi,
  LOCATION '.venv/bin/vgi-pdf-extractor-worker',
  PDF_PATH 'examples/scanned-invoice.pdf',
  OCR 'auto',
  VISION 'ollama'
);

SELECT name, value, status, evidence
FROM invoice.extract_fields('Invoice number,Amount due,Supplier,Purchase order',
                            page := 1, method := 'vision')
ORDER BY name;

SELECT product, units, price, _validation, _reference
FROM invoice.read_table('Produce orders', method := 'vision')
ORDER BY _row;

SELECT description, quantity, unit_price, _validation
FROM invoice.extract_data(
  'Extract every invoice line item',
  columns := {'description':'VARCHAR','quantity':'INTEGER','unit_price':'DECIMAL(18,2)'},
  method := 'vision',
  source_columns := '{"description":"product","quantity":"units","unit_price":"price"}',
  page := 1
)
ORDER BY _row;
