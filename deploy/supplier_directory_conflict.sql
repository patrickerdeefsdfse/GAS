CREATE TABLE IF NOT EXISTS supplier_directory_conflict(
    supplier TEXT NOT NULL, supplier_name TEXT NOT NULL,
    field TEXT NOT NULL CHECK(field IN ('email','phone')),
    contact_value TEXT NOT NULL CHECK(contact_value<>''), batch TEXT NOT NULL,
    PRIMARY KEY(supplier,field,contact_value,supplier_name)
);
