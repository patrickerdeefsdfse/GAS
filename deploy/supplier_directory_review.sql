CREATE TABLE IF NOT EXISTS supplier_directory_review(
    supplier TEXT PRIMARY KEY, supplier_name TEXT NOT NULL, batch TEXT NOT NULL,
    reason TEXT NOT NULL CHECK(reason IN ('编码非标准，MES未匹配到记录','近两年无送检记录'))
);
CREATE TABLE IF NOT EXISTS supplier_directory_supplement(
    supplier TEXT NOT NULL, supplier_name TEXT NOT NULL, name TEXT NOT NULL,
    email TEXT NOT NULL, phone TEXT NOT NULL, origin TEXT NOT NULL, batch TEXT NOT NULL,
    PRIMARY KEY(supplier,email,phone), CHECK(email<>'' OR phone<>'')
);
CREATE UNIQUE INDEX IF NOT EXISTS supplier_supplement_email ON supplier_directory_supplement(lower(email)) WHERE email<>'';
CREATE UNIQUE INDEX IF NOT EXISTS supplier_supplement_phone ON supplier_directory_supplement(phone) WHERE phone<>'';
