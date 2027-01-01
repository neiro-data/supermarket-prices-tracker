ALTER TABLE receipt_line ADD COLUMN article_no TEXT;

-- not unique: article numbers can be misread by OCR, they are evidence only
CREATE INDEX ix_chain_product_article ON chain_product (chain_id, article_no);
