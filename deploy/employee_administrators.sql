-- PostgreSQL. Apply inside the release transaction after checking the IAM directory sync.
-- Restrict migration to enabled, previously admitted employee accounts. Never create users.
WITH promoted AS (
    UPDATE account AS a SET role='reviewer'
    FROM iam_directory_account AS d
    WHERE a.name='iam:'||d.account_no AND d.status=1 AND d.account_no<>''
      AND a.role='reader' AND a.supplier='' AND a.enabled=1
      AND NOT EXISTS (SELECT 1 FROM supplier_master s WHERE s.code=d.account_no)
      AND NOT EXISTS (SELECT 1 FROM account x WHERE x.name=d.account_no
                      AND (x.supplier<>'' OR x.role IN ('supplier','supplier_portal','integration','reader')))
    RETURNING a.name
)
INSERT INTO audit(actor,action,detail)
SELECT 'system','管理员工权限',
       json_build_object('name',name,'role','reviewer','enabled',true,'source','IAM')::text
FROM promoted;

INSERT INTO employee_display(account_name,display_name,name_source)
SELECT a.name,trim(d.display_name),'iam'
FROM account a JOIN iam_directory_account d ON a.name='iam:'||d.account_no
WHERE a.enabled=1 AND a.role='reviewer' AND a.supplier='' AND d.status=1
  AND lower(trim(d.display_name)) NOT IN ('',lower(d.account_no),lower(a.name))
  AND NOT EXISTS (SELECT 1 FROM supplier_master s WHERE s.code=d.account_no)
  AND NOT EXISTS (SELECT 1 FROM account x WHERE x.name=d.account_no
                  AND (x.supplier<>'' OR x.role IN ('supplier','supplier_portal','integration','reader')))
ON CONFLICT(account_name) DO UPDATE SET display_name=excluded.display_name,name_source='iam'
WHERE employee_display.display_name<>excluded.display_name OR employee_display.name_source<>'iam';
