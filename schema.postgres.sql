
CREATE TABLE IF NOT EXISTS account(name TEXT PRIMARY KEY, role TEXT NOT NULL, supplier TEXT NOT NULL, salt BYTEA NOT NULL, digest BYTEA NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1, credential_version INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS login_attempt(token TEXT PRIMARY KEY,peer TEXT NOT NULL,at_epoch BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS auth_session(digest TEXT PRIMARY KEY,name TEXT NOT NULL REFERENCES account(name) ON DELETE CASCADE,
    expires_at BIGINT NOT NULL);
CREATE INDEX IF NOT EXISTS auth_session_expiry ON auth_session(expires_at);
CREATE INDEX IF NOT EXISTS login_by_peer ON login_attempt(peer,at_epoch);
CREATE INDEX IF NOT EXISTS login_by_time ON login_attempt(at_epoch);
CREATE TABLE IF NOT EXISTS iam_login_state(digest TEXT PRIMARY KEY,browser_digest TEXT NOT NULL,
    created_epoch BIGINT NOT NULL,expires_epoch BIGINT NOT NULL);
CREATE INDEX IF NOT EXISTS iam_login_state_expiry ON iam_login_state(expires_epoch);
CREATE TABLE IF NOT EXISTS workbench_migration(name TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS product_change_notice(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL,item TEXT NOT NULL,material TEXT NOT NULL,supplier TEXT NOT NULL,
 effective TEXT NOT NULL,reason TEXT NOT NULL,customer_plan TEXT NOT NULL,state TEXT NOT NULL,actor TEXT NOT NULL,
 updated TEXT NOT NULL,assessment TEXT NOT NULL DEFAULT '{}',notifications TEXT NOT NULL DEFAULT '{}',tasks TEXT NOT NULL DEFAULT '[]');
CREATE INDEX IF NOT EXISTS pcn_supplier ON product_change_notice(supplier,updated);
CREATE TABLE IF NOT EXISTS mes_vendor_sync_state(
 supplier TEXT PRIMARY KEY,attempted_at TEXT NOT NULL,success_at TEXT NOT NULL DEFAULT '',
 status TEXT NOT NULL,row_count INTEGER NOT NULL DEFAULT 0,added INTEGER NOT NULL DEFAULT 0,
 disabled INTEGER NOT NULL DEFAULT 0,resumed INTEGER NOT NULL DEFAULT 0,
 pending INTEGER NOT NULL DEFAULT 0,message TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS mes_vendor_link(
 record_key TEXT PRIMARY KEY,supplier TEXT NOT NULL,source_stamp TEXT NOT NULL,
 identity_stamp TEXT NOT NULL,active INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS mes_vendor_supplier ON mes_vendor_link(supplier);
CREATE TABLE IF NOT EXISTS bom_item_basic(
 code TEXT PRIMARY KEY,description TEXT NOT NULL,erp_id TEXT NOT NULL,bom_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS mes_pcn_record(
 code TEXT NOT NULL,item TEXT NOT NULL,applied_at TEXT NOT NULL,supplier_name TEXT NOT NULL,
 model TEXT NOT NULL,category TEXT NOT NULL,impact TEXT NOT NULL,details TEXT NOT NULL,fingerprint TEXT NOT NULL,
 is_current INTEGER NOT NULL DEFAULT 1,changed_at TEXT NOT NULL,PRIMARY KEY(code,item));
CREATE INDEX IF NOT EXISTS mes_pcn_latest ON mes_pcn_record(is_current,applied_at,code,item);
CREATE INDEX IF NOT EXISTS mes_pcn_item ON mes_pcn_record(item,code);
CREATE TABLE IF NOT EXISTS mes_pcn_link(
 code TEXT NOT NULL,item TEXT NOT NULL,pcn_id TEXT NOT NULL UNIQUE REFERENCES product_change_notice(id),
 PRIMARY KEY(code,item),FOREIGN KEY(code,item) REFERENCES mes_pcn_record(code,item));
CREATE TABLE IF NOT EXISTS mes_pcn_sync_run(
 started_at TEXT PRIMARY KEY,finished_at TEXT,status TEXT NOT NULL,from_date TEXT NOT NULL,
 source_count INTEGER NOT NULL DEFAULT 0,record_count INTEGER NOT NULL DEFAULT 0,
 changed_count INTEGER NOT NULL DEFAULT 0,message TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS employee_administrator(
    account_name TEXT PRIMARY KEY REFERENCES account(name) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS employee_display(account_name TEXT PRIMARY KEY REFERENCES account(name),display_name TEXT NOT NULL,
    name_source TEXT NOT NULL DEFAULT 'iam');
CREATE TABLE IF NOT EXISTS template_trial(actor TEXT NOT NULL,customer TEXT NOT NULL,version TEXT NOT NULL,preset TEXT NOT NULL,
 mapping TEXT NOT NULL,surveys TEXT NOT NULL,PRIMARY KEY(actor,customer,version));
CREATE TABLE IF NOT EXISTS session(token TEXT PRIMARY KEY, name TEXT REFERENCES account, expires DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS item(code TEXT PRIMARY KEY, description TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS qa_fixture_source(
    item TEXT NOT NULL REFERENCES item(code) ON DELETE CASCADE,
    supplier TEXT NOT NULL, PRIMARY KEY(item,supplier));
CREATE TABLE IF NOT EXISTS bom(project TEXT NOT NULL,bom TEXT NOT NULL,item TEXT REFERENCES item, PRIMARY KEY(project,bom,item));
CREATE INDEX IF NOT EXISTS bom_item ON bom(item);
CREATE INDEX IF NOT EXISTS bom_bom ON bom(bom);
CREATE TABLE IF NOT EXISTS bom_source(
    project TEXT NOT NULL,bom TEXT NOT NULL,item TEXT NOT NULL,supplier TEXT NOT NULL,
    actor TEXT NOT NULL,selected_at TEXT NOT NULL,PRIMARY KEY(project,bom,item),
    FOREIGN KEY(project,bom,item) REFERENCES bom(project,bom,item) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS relation(item TEXT REFERENCES item,supplier TEXT,mpn TEXT,brand TEXT,active INTEGER,exempt TEXT,PRIMARY KEY(item,supplier,mpn,brand));
CREATE INDEX IF NOT EXISTS relation_supplier_active ON relation(supplier,active);
CREATE TABLE IF NOT EXISTS supplier_master(
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    address TEXT NOT NULL,
    source TEXT NOT NULL,
    synced_at TEXT NOT NULL,
    source_version BIGINT
);
CREATE TABLE IF NOT EXISTS contact(id BIGSERIAL PRIMARY KEY,supplier TEXT,name TEXT,job TEXT,email TEXT,phone TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS contact_person_mailbox ON contact(supplier,lower(trim(email)),trim(name),trim(phone));
CREATE TABLE IF NOT EXISTS supplier_onboarding_reference(
    code TEXT PRIMARY KEY CHECK(code<>''), company TEXT NOT NULL CHECK(company<>''),
    source_row INTEGER NOT NULL UNIQUE CHECK(source_row>1), batch TEXT NOT NULL,
    people TEXT NOT NULL, phones TEXT NOT NULL, emails TEXT NOT NULL,
    findings TEXT NOT NULL
);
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
CREATE TABLE IF NOT EXISTS supplier_directory_conflict(
    supplier TEXT NOT NULL, supplier_name TEXT NOT NULL,
    field TEXT NOT NULL CHECK(field IN ('email','phone')),
    contact_value TEXT NOT NULL CHECK(contact_value<>''), batch TEXT NOT NULL,
    PRIMARY KEY(supplier,field,contact_value,supplier_name)
);
CREATE TABLE IF NOT EXISTS supplier_reference_contact(
    supplier TEXT NOT NULL, supplier_name TEXT NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL,
    batch TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '', origin TEXT NOT NULL DEFAULT '旧系统',
    PRIMARY KEY(supplier,email), CHECK(email<>'' OR phone<>''), CHECK(origin IN ('旧系统','ISP'))
);
CREATE UNIQUE INDEX IF NOT EXISTS supplier_reference_mail ON supplier_reference_contact(lower(email)) WHERE email<>'';
CREATE UNIQUE INDEX IF NOT EXISTS supplier_reference_phone ON supplier_reference_contact(phone) WHERE phone<>'';
CREATE TABLE IF NOT EXISTS sla(kind TEXT PRIMARY KEY,days INTEGER NOT NULL);
INSERT INTO sla VALUES('首次认证',30),('变更重认证',30) ON CONFLICT(kind) DO NOTHING;
CREATE TABLE IF NOT EXISTS task(id BIGSERIAL PRIMARY KEY,item TEXT REFERENCES item,supplier TEXT,kind TEXT,mpn TEXT,brand TEXT,order_no TEXT,line TEXT,received TEXT,due TEXT,state TEXT NOT NULL DEFAULT 'OPEN',reason TEXT,
    issued TEXT,issue_source TEXT NOT NULL DEFAULT 'recorded',account_hold INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS task_scope ON task(supplier,state,due);
CREATE INDEX IF NOT EXISTS task_source ON task(item,supplier,state,mpn,brand);
CREATE INDEX IF NOT EXISTS task_state_id ON task(state,id DESC);
CREATE INDEX IF NOT EXISTS task_kind_hold_id ON task(kind,account_hold,id DESC);
CREATE INDEX IF NOT EXISTS task_order_no ON task(order_no) WHERE order_no IS NOT NULL;
CREATE TABLE IF NOT EXISTS event(id TEXT PRIMARY KEY, fingerprint TEXT, result TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS event_order(seq BIGSERIAL PRIMARY KEY,event_id TEXT UNIQUE NOT NULL REFERENCES event(id),
    kind TEXT NOT NULL,occurred_at TEXT,source TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS event_order_recent ON event_order(kind,occurred_at,seq);
CREATE TABLE IF NOT EXISTS request_receipt(
    actor TEXT NOT NULL,
    request_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    result TEXT NOT NULL,
    PRIMARY KEY(actor,request_id)
);
CREATE TABLE IF NOT EXISTS order_line(order_no TEXT,line TEXT,payload TEXT,result TEXT,PRIMARY KEY(order_no,line));
CREATE TABLE IF NOT EXISTS gate(supplier TEXT PRIMARY KEY,frozen INTEGER,reason TEXT,actor TEXT);
CREATE TABLE IF NOT EXISTS exception_grant(id BIGSERIAL PRIMARY KEY,supplier TEXT,action TEXT,until_day TEXT,reason TEXT,actor TEXT);
CREATE TABLE IF NOT EXISTS material(id TEXT PRIMARY KEY, name TEXT, class TEXT, model TEXT, maker TEXT, supplier TEXT, state TEXT,revision INTEGER NOT NULL DEFAULT 1,color TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS material_daily_counter(
 business_day TEXT PRIMARY KEY, last_number INTEGER NOT NULL CHECK(last_number BETWEEN 0 AND 9999));
CREATE TABLE IF NOT EXISTS a17_material_review(
    material TEXT NOT NULL REFERENCES material(id), revision INTEGER NOT NULL, version TEXT NOT NULL,
    reviewer TEXT NOT NULL, reviewed_at TEXT NOT NULL, note TEXT NOT NULL,
    application TEXT NOT NULL CHECK(application IN ('普通','包装','电池')), report_sha TEXT NOT NULL, nd_bounds TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY(material,revision,version));
CREATE TABLE IF NOT EXISTS chemical(cas TEXT PRIMARY KEY,name TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS alias(term TEXT PRIMARY KEY,cas TEXT REFERENCES chemical);
CREATE INDEX IF NOT EXISTS chemical_name_casefold ON chemical(lower(name));
CREATE INDEX IF NOT EXISTS alias_term_casefold ON alias(lower(term));
CREATE TABLE IF NOT EXISTS chemical_name_source(cas TEXT PRIMARY KEY REFERENCES chemical(cas), source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chemical_labels(cas TEXT PRIMARY KEY REFERENCES chemical(cas),name_zh TEXT NOT NULL,name_en TEXT NOT NULL,source TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS chemical_labels_zh ON chemical_labels(lower(name_zh));
CREATE INDEX IF NOT EXISTS chemical_labels_en ON chemical_labels(lower(name_en));
INSERT INTO chemical(cas,name) VALUES('/','其它') ON CONFLICT DO NOTHING;
INSERT INTO chemical_labels(cas,name_zh,name_en,source) SELECT cas,'其它','other','内部填报选项' FROM chemical WHERE cas='/' ON CONFLICT DO NOTHING;
CREATE INDEX IF NOT EXISTS alias_by_cas ON alias(cas,term);
CREATE TABLE IF NOT EXISTS composition(material TEXT REFERENCES material,revision INTEGER,cas TEXT REFERENCES chemical,ppm DOUBLE PRECISION,PRIMARY KEY(material,revision,cas));
CREATE INDEX IF NOT EXISTS comp_cas ON composition(cas);
CREATE TABLE IF NOT EXISTS composition_other_line(
 material TEXT NOT NULL, revision INTEGER NOT NULL, cas TEXT NOT NULL DEFAULT '/' CHECK(cas='/'),
 line_no INTEGER NOT NULL CHECK(line_no>0), name TEXT NOT NULL, ppm DOUBLE PRECISION NOT NULL CHECK(ppm>=0 AND ppm<=1000000),
 remark TEXT NOT NULL, PRIMARY KEY(material,revision,line_no),
 FOREIGN KEY(material,revision,cas) REFERENCES composition(material,revision,cas) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS evidence(id BIGSERIAL PRIMARY KEY,material TEXT REFERENCES material,revision INTEGER,kind TEXT,number TEXT,issued TEXT,expires TEXT, filename TEXT,sha TEXT,data BYTEA,values_json TEXT,UNIQUE(material,revision,kind,number));
CREATE TABLE IF NOT EXISTS evidence_superseded(
    evidence_id BIGINT PRIMARY KEY REFERENCES evidence(id),
    replaced_by BIGINT NOT NULL REFERENCES evidence(id),
    original_number TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL,
    superseded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS evidence_reach_use(
    evidence_id BIGINT PRIMARY KEY REFERENCES evidence(id), use_notes TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS link(id BIGSERIAL PRIMARY KEY,item TEXT REFERENCES item,material TEXT REFERENCES material,path TEXT, quantity DOUBLE PRECISION,weight DOUBLE PRECISION,unit TEXT, valid_revision INTEGER NOT NULL,UNIQUE(item,material,path));
CREATE INDEX IF NOT EXISTS link_material ON link(material);
CREATE TABLE IF NOT EXISTS material_revision(material TEXT NOT NULL REFERENCES material(id),revision INTEGER NOT NULL,
    snapshot TEXT NOT NULL,actor TEXT,action TEXT NOT NULL,captured_at TEXT,PRIMARY KEY(material,revision));
CREATE TABLE IF NOT EXISTS discarded_material_revision(material TEXT NOT NULL REFERENCES material(id),revision INTEGER NOT NULL,
    published_revision INTEGER NOT NULL,PRIMARY KEY(material,revision),CHECK(revision>published_revision));
CREATE TABLE IF NOT EXISTS link_history(id BIGSERIAL PRIMARY KEY,link_id BIGINT NOT NULL,material TEXT NOT NULL REFERENCES material(id),
    actor TEXT NOT NULL,action TEXT NOT NULL,occurred_at TEXT NOT NULL,before_json TEXT,after_json TEXT);
CREATE INDEX IF NOT EXISTS link_history_material ON link_history(material,id);
CREATE TABLE IF NOT EXISTS survey_type(name TEXT PRIMARY KEY);
INSERT INTO survey_type VALUES('HF'),('REACH'),('POPs'),('PFAS') ON CONFLICT(name) DO NOTHING;
CREATE TABLE IF NOT EXISTS survey(material TEXT REFERENCES material,revision INTEGER,name TEXT REFERENCES survey_type,PRIMARY KEY(material,revision,name));
CREATE TABLE IF NOT EXISTS standard(customer TEXT,version TEXT,anchor TEXT,rules TEXT,actor TEXT,active INTEGER,PRIMARY KEY(customer,version));
CREATE UNIQUE INDEX IF NOT EXISTS active_standard ON standard(customer) WHERE active=1;
CREATE TABLE IF NOT EXISTS template(customer TEXT,version TEXT,mapping TEXT,surveys TEXT,active INTEGER,PRIMARY KEY(customer,version));
CREATE UNIQUE INDEX IF NOT EXISTS active_template ON template(customer) WHERE active=1;
CREATE TABLE IF NOT EXISTS customer_template_layout(customer TEXT NOT NULL,version TEXT NOT NULL,layout TEXT NOT NULL,
    PRIMARY KEY(customer,version),FOREIGN KEY(customer,version) REFERENCES template(customer,version));
CREATE TABLE IF NOT EXISTS customer_template_original(customer TEXT NOT NULL,version TEXT NOT NULL,filename TEXT NOT NULL,
    sha TEXT NOT NULL,content BYTEA NOT NULL,PRIMARY KEY(customer,version),
    FOREIGN KEY(customer,version) REFERENCES template(customer,version));
CREATE TABLE IF NOT EXISTS assessment(id BIGSERIAL PRIMARY KEY,item TEXT REFERENCES item,customer TEXT,actor TEXT,created TEXT,verdict TEXT,detail TEXT);
CREATE TABLE IF NOT EXISTS notice(id BIGSERIAL PRIMARY KEY,kind TEXT,ref TEXT,recipient TEXT,status TEXT,UNIQUE(kind,ref,recipient));
CREATE TABLE IF NOT EXISTS notice_delivery(notice_id BIGINT PRIMARY KEY REFERENCES notice(id),
    attempts INTEGER NOT NULL DEFAULT 0, claimed_at TEXT, retry_at TEXT, sent_at TEXT, last_error TEXT);
CREATE INDEX IF NOT EXISTS notice_status ON notice(status,id);
CREATE INDEX IF NOT EXISTS notice_kind_ref ON notice(kind,ref);
CREATE TABLE IF NOT EXISTS audit(id BIGSERIAL PRIMARY KEY,created TEXT DEFAULT (CURRENT_TIMESTAMP::TEXT),actor TEXT,action TEXT,detail TEXT);
CREATE INDEX IF NOT EXISTS audit_action_id ON audit(action,id DESC);
CREATE INDEX IF NOT EXISTS audit_material_events ON audit ((detail::jsonb ->> 'material'),id);
CREATE INDEX IF NOT EXISTS audit_task_events ON audit ((coalesce(detail::jsonb ->> 'task_id',detail::jsonb ->> 'task')),id);
CREATE TABLE IF NOT EXISTS request_log(id BIGSERIAL PRIMARY KEY,occurred_at TEXT NOT NULL,occurred_epoch BIGINT NOT NULL,
    actor TEXT NOT NULL,role TEXT NOT NULL,supplier TEXT NOT NULL,peer TEXT NOT NULL DEFAULT '',method TEXT NOT NULL,path TEXT NOT NULL,
    status INTEGER NOT NULL,duration_ms DOUBLE PRECISION NOT NULL,request_id TEXT NOT NULL UNIQUE,outcome TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS request_log_time ON request_log(occurred_epoch,id);
CREATE INDEX IF NOT EXISTS request_log_status ON request_log(status,id);
CREATE TABLE IF NOT EXISTS ai_provider_call(
    id BIGSERIAL PRIMARY KEY,occurred_at TEXT NOT NULL,occurred_epoch BIGINT NOT NULL,
    provider TEXT NOT NULL,model TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('SUCCESS','AUTH_ERROR','RATE_LIMITED','HTTP_ERROR','TIMEOUT','NETWORK_ERROR','INVALID_RESPONSE')),
    http_status INTEGER,duration_ms REAL NOT NULL,request_id TEXT);
CREATE INDEX IF NOT EXISTS ai_provider_call_recent ON ai_provider_call(provider,model,occurred_at,id);
CREATE INDEX IF NOT EXISTS ai_provider_call_period ON ai_provider_call(provider,model,occurred_epoch);
CREATE INDEX IF NOT EXISTS ai_provider_call_success ON ai_provider_call(provider,model,outcome,occurred_at,id);
CREATE TABLE IF NOT EXISTS ai_call_usage(
    call_id BIGINT PRIMARY KEY REFERENCES ai_provider_call(id) ON DELETE CASCADE,
    feature TEXT NOT NULL,served_model TEXT,request_bytes BIGINT NOT NULL,response_bytes BIGINT,
    input_tokens BIGINT,output_tokens BIGINT,total_tokens BIGINT,
    cache_hit_tokens BIGINT,cache_miss_tokens BIGINT,reasoning_tokens BIGINT);
CREATE INDEX IF NOT EXISTS ai_calls_by_time ON ai_provider_call(occurred_epoch,id);
CREATE TABLE IF NOT EXISTS ai_local_use(occurred_epoch BIGINT NOT NULL,feature TEXT NOT NULL,mode TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ai_local_period ON ai_local_use(occurred_epoch,feature);

CREATE TABLE IF NOT EXISTS mcp_employee_credential(
    name TEXT PRIMARY KEY REFERENCES account(name) ON DELETE CASCADE,
    digest TEXT UNIQUE NOT NULL, account_version INTEGER NOT NULL, issued_epoch BIGINT NOT NULL, expires_epoch BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS evidence_verification(
    evidence_id BIGINT NOT NULL REFERENCES evidence(id), sha TEXT NOT NULL, version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('MATCH','MISMATCH','UNCONFIRMED')), source TEXT NOT NULL,
    reference TEXT NOT NULL, note TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(evidence_id,sha,version));

CREATE TABLE IF NOT EXISTS evidence_pdf_comparison(
    evidence_id BIGINT NOT NULL REFERENCES evidence(id), sha TEXT NOT NULL, version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('IDENTICAL','DIFFERENT','NOT_OBTAINED')),
    official_sha TEXT, reference TEXT NOT NULL, details TEXT NOT NULL,
    actor TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(evidence_id,sha,version));
CREATE TABLE IF NOT EXISTS supplier_issuer_job(
    supplier TEXT NOT NULL, sha TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL,
    available_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, checked_at TEXT,
    outcome TEXT, message TEXT, issuer TEXT, link_digest TEXT, official_sha TEXT, comparison TEXT,
    PRIMARY KEY(supplier,sha));
CREATE INDEX IF NOT EXISTS supplier_issuer_queue ON supplier_issuer_job(available_at) WHERE state<>'COMPLETE';
CREATE TABLE IF NOT EXISTS supplier_issuer_target(
    evidence_id BIGINT PRIMARY KEY REFERENCES evidence(id), supplier TEXT NOT NULL, sha TEXT NOT NULL,
    FOREIGN KEY(supplier,sha) REFERENCES supplier_issuer_job(supplier,sha));
CREATE INDEX IF NOT EXISTS supplier_issuer_target_report ON supplier_issuer_target(supplier,sha);
CREATE TABLE IF NOT EXISTS evidence_issuer_lookup(
    evidence_id BIGINT NOT NULL REFERENCES evidence(id),sha TEXT NOT NULL,attempt INTEGER NOT NULL,
    status TEXT NOT NULL,message TEXT NOT NULL,issuer TEXT NOT NULL,checked_at TEXT NOT NULL,
    actor TEXT NOT NULL,link_digest TEXT NOT NULL,PRIMARY KEY(evidence_id,sha,attempt));
CREATE TABLE IF NOT EXISTS evidence_issuer_pdf(
    official_sha TEXT PRIMARY KEY, data BYTEA NOT NULL);
CREATE TABLE IF NOT EXISTS evidence_stamp_confirmation(
    evidence_id BIGINT NOT NULL,sha TEXT NOT NULL,version INTEGER NOT NULL,official_sha TEXT NOT NULL,
    actor TEXT NOT NULL,confirmed_at TEXT NOT NULL,PRIMARY KEY(evidence_id,sha,version),
    FOREIGN KEY(evidence_id,sha,version) REFERENCES evidence_pdf_comparison(evidence_id,sha,version),
    FOREIGN KEY(official_sha) REFERENCES evidence_issuer_pdf(official_sha));
CREATE TABLE IF NOT EXISTS evidence_official_pending(
    evidence_id BIGINT NOT NULL REFERENCES evidence(id), sha TEXT NOT NULL, official_sha TEXT NOT NULL,
    reference TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(evidence_id,sha,official_sha));
CREATE TABLE IF NOT EXISTS msds_review_ack(
    evidence_id BIGINT NOT NULL REFERENCES evidence(id),source_sha TEXT NOT NULL,actor TEXT NOT NULL,
    PRIMARY KEY(evidence_id,source_sha,actor));
CREATE TABLE IF NOT EXISTS task_certification(task_id BIGINT PRIMARY KEY REFERENCES task(id),
    item TEXT NOT NULL REFERENCES item(code),supplier TEXT NOT NULL,mpn TEXT NOT NULL,brand TEXT NOT NULL,
    approved_at TEXT NOT NULL,fingerprint TEXT NOT NULL,snapshot TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS task_certification_source ON task_certification(item,supplier,mpn,brand,task_id);
CREATE TABLE IF NOT EXISTS task_final_material_checks(task_id BIGINT PRIMARY KEY REFERENCES task(id),
    result TEXT NOT NULL, structure TEXT NOT NULL, closed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS task_a17_review(task_id BIGINT NOT NULL REFERENCES task(id), round_token TEXT NOT NULL,
    customer TEXT NOT NULL, material TEXT NOT NULL, revision INTEGER NOT NULL, report_sha TEXT NOT NULL,
    standard_version TEXT NOT NULL DEFAULT 'A17',
    scope_checks TEXT NOT NULL DEFAULT '{}',
    note TEXT NOT NULL, application TEXT NOT NULL, nd_bounds TEXT NOT NULL, reviewer TEXT NOT NULL, reviewed_at TEXT NOT NULL,
    PRIMARY KEY(task_id,round_token,customer,material));
CREATE TABLE IF NOT EXISTS task_first_stage_approval(task_id BIGINT NOT NULL REFERENCES task(id), round_token TEXT NOT NULL,
    customer TEXT NOT NULL, fingerprint TEXT NOT NULL, assessment TEXT NOT NULL, checks TEXT NOT NULL,
    PRIMARY KEY(task_id,round_token,customer));
CREATE TABLE IF NOT EXISTS task_material_decision(task_id BIGINT NOT NULL REFERENCES task(id), round_token TEXT NOT NULL,
    customer TEXT NOT NULL, material TEXT NOT NULL, basis TEXT NOT NULL, decision TEXT NOT NULL, note TEXT NOT NULL,
    actor TEXT NOT NULL, decided_at TEXT NOT NULL, PRIMARY KEY(task_id,round_token,customer,material));

CREATE TABLE IF NOT EXISTS announcement(id BIGSERIAL PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL,
    author TEXT NOT NULL, updated_at TEXT NOT NULL, published_at TEXT);
CREATE TABLE IF NOT EXISTS supplier_contact_check(supplier TEXT PRIMARY KEY, confirmed_on TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS supplier_suggestion(
    id BIGSERIAL PRIMARY KEY, supplier TEXT NOT NULL, supplier_name TEXT NOT NULL,
    category TEXT NOT NULL CHECK(category IN ('platform','environment','other')),
    body TEXT NOT NULL, client_id TEXT NOT NULL, created_at TEXT NOT NULL,
    read_at TEXT, reader TEXT, UNIQUE(supplier,client_id));
CREATE INDEX IF NOT EXISTS supplier_suggestion_unread ON supplier_suggestion(id) WHERE read_at IS NULL;
CREATE INDEX IF NOT EXISTS supplier_suggestion_rate ON supplier_suggestion(supplier,created_at);
CREATE TABLE IF NOT EXISTS supplier_suggestion_attachment(
    suggestion_id BIGINT NOT NULL REFERENCES supplier_suggestion(id), position INTEGER NOT NULL CHECK(position BETWEEN 1 AND 5),
    filename TEXT NOT NULL, mime TEXT NOT NULL, sha TEXT NOT NULL CHECK(length(sha)=64),
    byte_size INTEGER NOT NULL CHECK(byte_size BETWEEN 1 AND 10485760), content BYTEA NOT NULL,
    PRIMARY KEY(suggestion_id,position));
CREATE TABLE IF NOT EXISTS supplier_recovery_mailbox(supplier TEXT PRIMARY KEY,email TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS supplier_password_attempt(token TEXT PRIMARY KEY,owner TEXT NOT NULL,at_epoch BIGINT NOT NULL);
CREATE INDEX IF NOT EXISTS supplier_password_owner ON supplier_password_attempt(owner,at_epoch);
CREATE TABLE IF NOT EXISTS supplier_access_challenge(id TEXT PRIMARY KEY,owner TEXT NOT NULL,purpose TEXT NOT NULL,
 peer TEXT NOT NULL,created_at BIGINT NOT NULL,code_hash TEXT NOT NULL,recipient_hash TEXT NOT NULL,
 version INTEGER NOT NULL,delivered INTEGER NOT NULL,attempts INTEGER NOT NULL,expires_at BIGINT,link_hash TEXT);
CREATE INDEX IF NOT EXISTS supplier_access_peer ON supplier_access_challenge(peer,created_at);
CREATE INDEX IF NOT EXISTS supplier_access_owner ON supplier_access_challenge(owner,created_at);
CREATE TABLE IF NOT EXISTS supplier_login_device(id TEXT PRIMARY KEY,name TEXT NOT NULL,at_time TEXT NOT NULL,peer TEXT NOT NULL,device TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS supplier_login_device_name ON supplier_login_device(name,at_time);
CREATE INDEX IF NOT EXISTS audit_supplier_activity ON audit(actor,action,created,id);
CREATE INDEX IF NOT EXISTS audit_supplier_invitation ON audit(created) WHERE action='发送供应商密码设置链接';
CREATE INDEX IF NOT EXISTS supplier_last_business ON audit(actor,created DESC,id DESC) WHERE action IN ('receive','batch_receive','material','material_packet','composition','evidence','submit','delete_material','revise','link','batch_link','task_submit','task_edit','task_material_weights','task_material_detach','contact','remove_contact','提交调查反馈','提交认证审核','修正草稿报告信息','修正草稿 RoHS 结果','更新报告补充件','撤回材料审核','撤回认证审核','撤回调查审核','维护供应商负责人','确认供应商联系方式','PCN 申请');
CREATE INDEX IF NOT EXISTS supplier_member_account ON account(supplier,name) WHERE role='supplier';
CREATE TABLE IF NOT EXISTS supplier_password_policy(name TEXT PRIMARY KEY REFERENCES account(name), changed_at BIGINT NOT NULL, first_contacts INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS contact_confirmation_event(id TEXT PRIMARY KEY,supplier TEXT NOT NULL,actor TEXT NOT NULL,at_time TEXT NOT NULL,peer TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS contact_confirmation_supplier ON contact_confirmation_event(supplier,at_time);
CREATE TABLE IF NOT EXISTS learning_attendance(name TEXT NOT NULL,course TEXT NOT NULL,supplier TEXT NOT NULL,
 signed_at TEXT NOT NULL,passed_at TEXT,PRIMARY KEY(name,course));
CREATE TABLE IF NOT EXISTS learning_attempt(id TEXT PRIMARY KEY,name TEXT NOT NULL,course TEXT NOT NULL,
 at_time TEXT NOT NULL,score INTEGER NOT NULL,passed INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS learning_attempt_name ON learning_attempt(name,course,at_time);
CREATE TABLE IF NOT EXISTS supplier_guide_seen(name TEXT PRIMARY KEY,seen_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS task_activity(task_id BIGINT NOT NULL REFERENCES task(id),
    action TEXT NOT NULL, actor TEXT NOT NULL, occurred_at TEXT NOT NULL,
    PRIMARY KEY(task_id,action));
CREATE TABLE IF NOT EXISTS survey_batch(id BIGSERIAL PRIMARY KEY, title TEXT NOT NULL, prompt TEXT NOT NULL, due TEXT NOT NULL,
    created_at TEXT NOT NULL, author TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS survey_task(task_id BIGINT PRIMARY KEY REFERENCES task(id),
    batch_id BIGINT NOT NULL REFERENCES survey_batch(id), survey_response TEXT NOT NULL DEFAULT '',
    review_note TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS survey_task_batch ON survey_task(batch_id);
CREATE TABLE IF NOT EXISTS survey_attachment(
    batch_id BIGINT NOT NULL REFERENCES survey_batch(id) ON DELETE CASCADE,
    sha TEXT NOT NULL, filename TEXT NOT NULL, byte_size INTEGER NOT NULL, content BYTEA NOT NULL,
    PRIMARY KEY(batch_id,sha,filename));
CREATE TABLE IF NOT EXISTS survey_reply_submission(task_id BIGINT NOT NULL REFERENCES task(id),
    round_number INTEGER NOT NULL, response TEXT NOT NULL, correction_note TEXT NOT NULL,
    actor TEXT NOT NULL, submitted_at TEXT NOT NULL, PRIMARY KEY(task_id,round_number));
CREATE TABLE IF NOT EXISTS survey_reply_attachment(task_id BIGINT NOT NULL, round_number INTEGER NOT NULL,
    sha TEXT NOT NULL, filename TEXT NOT NULL, byte_size INTEGER NOT NULL, content BYTEA NOT NULL,
    PRIMARY KEY(task_id,round_number,sha,filename),
    FOREIGN KEY(task_id,round_number) REFERENCES survey_reply_submission(task_id,round_number));
CREATE TABLE IF NOT EXISTS reminder_policy(kind TEXT PRIMARY KEY, lead_days INTEGER NOT NULL,
    interval_days INTEGER NOT NULL, enabled INTEGER NOT NULL);
INSERT INTO reminder_policy VALUES('task',15,1,1),('report',15,1,1) ON CONFLICT(kind) DO NOTHING;
CREATE TABLE IF NOT EXISTS reminder_schedule(kind TEXT NOT NULL, ref TEXT NOT NULL,
    created_on TEXT NOT NULL, PRIMARY KEY(kind,ref));
CREATE TABLE IF NOT EXISTS chemical_source(cas TEXT PRIMARY KEY REFERENCES chemical(cas),
    source TEXT NOT NULL, source_ref TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS erp_batch(kind TEXT NOT NULL,batch_id TEXT NOT NULL,payload_sha TEXT NOT NULL,
    result TEXT NOT NULL,received_at TEXT NOT NULL,PRIMARY KEY(kind,batch_id));
CREATE INDEX IF NOT EXISTS erp_batch_recent ON erp_batch(received_at DESC,kind,batch_id);
CREATE TABLE IF NOT EXISTS erp_v2_batch (
    resource TEXT NOT NULL, batch_id TEXT NOT NULL, payload_sha TEXT NOT NULL,
    result TEXT NOT NULL, received_at TEXT NOT NULL, PRIMARY KEY (resource,batch_id)
);
CREATE TABLE IF NOT EXISTS erp_v2_cert_request (
    request_id TEXT PRIMARY KEY NOT NULL, payload_sha TEXT NOT NULL,
    result TEXT NOT NULL, received_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS erp_account_scope(name TEXT PRIMARY KEY REFERENCES account(name) ON DELETE CASCADE,
    prefix TEXT NOT NULL CHECK (prefix='QA-'));
CREATE TABLE IF NOT EXISTS rohs_exemption_clause(code TEXT NOT NULL,substance TEXT NOT NULL,description TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1,PRIMARY KEY(code,substance));
CREATE TABLE IF NOT EXISTS evidence_sample(evidence_id BIGINT PRIMARY KEY REFERENCES evidence(id),sample TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS evidence_exemption(evidence_id BIGINT NOT NULL REFERENCES evidence(id),substance TEXT NOT NULL,code TEXT NOT NULL,description TEXT NOT NULL,PRIMARY KEY(evidence_id,substance));
CREATE TABLE IF NOT EXISTS draft_other_detail(
    material TEXT NOT NULL REFERENCES material(id), revision INTEGER NOT NULL, remark TEXT NOT NULL,
    PRIMARY KEY(material,revision));
CREATE TABLE IF NOT EXISTS material_draft_form(
    material TEXT NOT NULL REFERENCES material(id), revision INTEGER NOT NULL, fields TEXT NOT NULL,
    PRIMARY KEY(material,revision));
CREATE TABLE IF NOT EXISTS report_metadata(
    evidence_id BIGINT PRIMARY KEY REFERENCES evidence(id), issuer TEXT NOT NULL, conclusion TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS supplier_report_reading(
    evidence_id BIGINT PRIMARY KEY REFERENCES evidence(id), summary_json TEXT NOT NULL, supplier_note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS ai_rohs_submission_stat(
    occurred_epoch BIGINT NOT NULL, issuer_group TEXT NOT NULL, substance TEXT NOT NULL,
    compared INTEGER NOT NULL, matched INTEGER NOT NULL, PRIMARY KEY(occurred_epoch,issuer_group,substance));
CREATE TABLE IF NOT EXISTS evidence_rohs_limits(evidence_id BIGINT PRIMARY KEY REFERENCES evidence(id), limits_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS erp_bom_snapshot(project TEXT NOT NULL,bom TEXT NOT NULL,version TEXT NOT NULL,
    source_version BIGINT NOT NULL,digest TEXT NOT NULL,PRIMARY KEY(project,bom));
CREATE TABLE IF NOT EXISTS erp_reference(kind TEXT NOT NULL,record_key TEXT NOT NULL,payload TEXT NOT NULL,
    updated_at TEXT NOT NULL,PRIMARY KEY(kind,record_key));
CREATE INDEX IF NOT EXISTS erp_reference_erp_id ON erp_reference(kind,(payload::jsonb #>> '{details,erp_id}')) WHERE (payload::jsonb #>> '{details,erp_id}') IS NOT NULL;
CREATE INDEX IF NOT EXISTS erp_reference_mfg_item ON erp_reference(kind,(payload::jsonb ->> 'item'),(payload::jsonb ->> 'manufacturer_code')) WHERE (payload::jsonb ->> 'item') IS NOT NULL;
CREATE INDEX IF NOT EXISTS erp_reference_source_supplier_id ON erp_reference(kind,(payload::jsonb #>> '{details,supplier_id}')) WHERE (payload::jsonb #>> '{details,supplier_id}') IS NOT NULL;
CREATE TABLE IF NOT EXISTS erp_legacy_message(
    id BIGSERIAL PRIMARY KEY,kind TEXT NOT NULL,message_id TEXT NOT NULL,digest TEXT NOT NULL,
    raw_payload TEXT NOT NULL,received_at TEXT NOT NULL,row_count INTEGER NOT NULL,
    result TEXT NOT NULL,UNIQUE(kind,message_id,digest));
CREATE INDEX IF NOT EXISTS erp_legacy_latest ON erp_legacy_message(kind,message_id,id DESC);
CREATE TABLE IF NOT EXISTS erp_account_gate(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    enabled_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS erp_flow_retry_policy(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    after_id BIGINT NOT NULL CHECK(after_id>=0),
    enabled_at TEXT NOT NULL,
    last_archive BIGINT NOT NULL DEFAULT 0,
    last_row INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS task_submission(task_id BIGINT PRIMARY KEY REFERENCES task(id),
    feedback TEXT NOT NULL DEFAULT '', review_note TEXT NOT NULL DEFAULT '', submitted_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS task_weighing_photo(
    task_id BIGINT NOT NULL REFERENCES task(id), version INTEGER NOT NULL CHECK(version>0),
    sha TEXT NOT NULL CHECK(length(sha)=64), filename TEXT NOT NULL, mime TEXT NOT NULL,
    byte_size INTEGER NOT NULL CHECK(byte_size BETWEEN 1 AND 10485760), content BYTEA NOT NULL,
    actor TEXT NOT NULL, uploaded_at TEXT NOT NULL, PRIMARY KEY(task_id,version));
CREATE INDEX IF NOT EXISTS material_supplier_id ON material(supplier,id);
CREATE INDEX IF NOT EXISTS material_state_id ON material(state,id);
CREATE INDEX IF NOT EXISTS material_state_supplier ON material(state,supplier);
CREATE INDEX IF NOT EXISTS task_supplier_id ON task(supplier,id);
CREATE INDEX IF NOT EXISTS evidence_latest_report ON evidence(material,revision,kind,issued DESC,id DESC);
CREATE INDEX IF NOT EXISTS evidence_sha ON evidence(sha);
CREATE TABLE IF NOT EXISTS company_environment_contact(
    id INTEGER PRIMARY KEY CHECK(id=1),name TEXT NOT NULL,email TEXT NOT NULL,phone TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS company_contact_directory(
    id BIGSERIAL PRIMARY KEY,name TEXT NOT NULL,email TEXT NOT NULL,phone TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS company_contact_email ON company_contact_directory(lower(email));
CREATE TABLE IF NOT EXISTS supplier_role_contact(
    supplier TEXT NOT NULL,role TEXT NOT NULL,name TEXT NOT NULL,email TEXT NOT NULL,phone TEXT NOT NULL,
    PRIMARY KEY(supplier,role));
CREATE TABLE IF NOT EXISTS supplier_role_contact_preference(
    supplier TEXT NOT NULL,role TEXT NOT NULL,gender TEXT NOT NULL,remark TEXT NOT NULL,
    mail_enabled INTEGER NOT NULL CHECK(mail_enabled IN (0,1)),PRIMARY KEY(supplier,role),
    FOREIGN KEY(supplier,role) REFERENCES supplier_role_contact(supplier,role) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS contact_preference(
    contact_id BIGINT PRIMARY KEY REFERENCES contact(id) ON DELETE CASCADE,gender TEXT NOT NULL,remark TEXT NOT NULL,
    mail_enabled INTEGER NOT NULL CHECK(mail_enabled IN (0,1)));
CREATE TABLE IF NOT EXISTS announcement_attachment(
    announcement_id BIGINT NOT NULL REFERENCES announcement(id) ON DELETE CASCADE,sha TEXT NOT NULL,
    filename TEXT NOT NULL,byte_size BIGINT NOT NULL,content BYTEA NOT NULL,PRIMARY KEY(announcement_id,sha));
CREATE TABLE IF NOT EXISTS announcement_archive(
    id TEXT PRIMARY KEY, announcement_id BIGINT NOT NULL, revision TEXT NOT NULL,
    title TEXT NOT NULL, content TEXT NOT NULL, author TEXT NOT NULL, published_at TEXT NOT NULL,
    archived_at TEXT NOT NULL, archived_by TEXT NOT NULL, reason TEXT NOT NULL, UNIQUE(announcement_id,revision));
CREATE INDEX IF NOT EXISTS announcement_archive_chronology ON announcement_archive(archived_at,id);
CREATE TABLE IF NOT EXISTS announcement_archive_blob(
    sha TEXT PRIMARY KEY, content BYTEA NOT NULL);
CREATE TABLE IF NOT EXISTS announcement_archive_attachment(
    archive_id TEXT NOT NULL REFERENCES announcement_archive(id),
    sha TEXT NOT NULL REFERENCES announcement_archive_blob(sha), filename TEXT NOT NULL,
    byte_size BIGINT NOT NULL, PRIMARY KEY(archive_id,sha));
CREATE TABLE IF NOT EXISTS announcement_archive_receipt(
    archive_id TEXT NOT NULL REFERENCES announcement_archive(id), account_name TEXT NOT NULL,
    PRIMARY KEY(archive_id,account_name));
CREATE TABLE IF NOT EXISTS announcement_retention(
    id INTEGER PRIMARY KEY CHECK(id=1),months INTEGER NOT NULL CHECK(months BETWEEN 1 AND 36));
CREATE TABLE IF NOT EXISTS announcement_receipt(
    announcement_id BIGINT NOT NULL REFERENCES announcement(id) ON DELETE CASCADE,
    account_name TEXT NOT NULL REFERENCES account(name) ON DELETE CASCADE,
    revision TEXT NOT NULL,PRIMARY KEY(account_name,announcement_id));

CREATE TABLE IF NOT EXISTS material_staged_pdf(
    actor TEXT NOT NULL,sha TEXT NOT NULL,filename TEXT NOT NULL,PRIMARY KEY(actor,sha,filename));
CREATE TABLE IF NOT EXISTS material_file_version(
    material TEXT NOT NULL REFERENCES material(id),revision INTEGER NOT NULL,kind TEXT NOT NULL,
    slot TEXT NOT NULL,version INTEGER NOT NULL,sha TEXT NOT NULL,filename TEXT NOT NULL,
    actor TEXT NOT NULL,created TEXT NOT NULL,PRIMARY KEY(material,revision,kind,slot,version));
CREATE TABLE IF NOT EXISTS rohs_claim_review(
    evidence_id BIGINT NOT NULL REFERENCES evidence(id),substance TEXT NOT NULL,material_class TEXT NOT NULL,
    basis_sha TEXT NOT NULL,basis_filename TEXT NOT NULL,rationale TEXT NOT NULL,expires TEXT NOT NULL,
    customer TEXT NOT NULL,customer_acceptance TEXT NOT NULL,approved_by TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(evidence_id,substance));
CREATE TABLE IF NOT EXISTS rohs_clause_scope(
    substance TEXT NOT NULL,code TEXT NOT NULL,categories TEXT NOT NULL,expires TEXT NOT NULL,
    PRIMARY KEY(substance,code));
CREATE TABLE IF NOT EXISTS rohs_clause_review_config(
    substance TEXT NOT NULL,code TEXT NOT NULL,rationale TEXT NOT NULL,expires TEXT NOT NULL,
    customer TEXT NOT NULL,customer_acceptance TEXT NOT NULL,basis_sha TEXT NOT NULL,basis_filename TEXT NOT NULL,
    PRIMARY KEY(substance,code),FOREIGN KEY(code,substance) REFERENCES rohs_exemption_clause(code,substance));

CREATE TABLE IF NOT EXISTS flow_review_archive(
  id BIGSERIAL PRIMARY KEY, subject TEXT NOT NULL, ref TEXT NOT NULL, supplier TEXT NOT NULL,
  revision INTEGER, action TEXT NOT NULL, actor TEXT NOT NULL, captured_at TEXT NOT NULL,
  digest TEXT NOT NULL, snapshot TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS flow_review_archive_lookup ON flow_review_archive(subject,ref,supplier,id DESC);
CREATE INDEX IF NOT EXISTS flow_review_archive_captured ON flow_review_archive(captured_at);
CREATE TABLE IF NOT EXISTS flow_review_stage(
  subject TEXT NOT NULL, ref TEXT NOT NULL, round_token TEXT NOT NULL,
  reviewer TEXT, started_at TEXT, PRIMARY KEY(subject,ref));
CREATE TABLE IF NOT EXISTS certification_ai_brief(
  task_id BIGINT PRIMARY KEY REFERENCES task(id) ON DELETE CASCADE,
  basis TEXT NOT NULL, state TEXT NOT NULL, text TEXT NOT NULL, lease TEXT NOT NULL, retry_at BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS flow_rectification(
  subject TEXT NOT NULL, ref TEXT NOT NULL, cycle INTEGER NOT NULL,
  returned_at TEXT NOT NULL, actor TEXT NOT NULL, target TEXT NOT NULL, category TEXT NOT NULL,
  checklist TEXT NOT NULL, baseline TEXT NOT NULL, correction_note TEXT, differences TEXT,
  PRIMARY KEY(subject,ref,cycle));

CREATE TABLE IF NOT EXISTS mineral_task(
 id TEXT PRIMARY KEY, supplier TEXT NOT NULL REFERENCES supplier_master(code), title TEXT NOT NULL, year INTEGER NOT NULL,
 requirements TEXT NOT NULL, due TEXT NOT NULL, correction_due TEXT NOT NULL DEFAULT '',
 state TEXT NOT NULL DEFAULT 'OPEN', created TEXT NOT NULL, creator TEXT NOT NULL, updated TEXT NOT NULL,
 dispute_state TEXT NOT NULL DEFAULT '', dispute_note TEXT NOT NULL DEFAULT '', dispute_proof TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS mineral_task_supplier ON mineral_task(supplier,state,due);
CREATE INDEX IF NOT EXISTS mineral_task_state ON mineral_task(state,due);
CREATE TABLE IF NOT EXISTS mineral_issue_member(task TEXT PRIMARY KEY REFERENCES mineral_task(id), batch_id TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS mineral_issue_batch ON mineral_issue_member(batch_id,task);
CREATE TABLE IF NOT EXISTS mineral_notice_target(
 task TEXT PRIMARY KEY REFERENCES mineral_task(id) ON DELETE CASCADE,
 supplier TEXT NOT NULL, supplier_name TEXT NOT NULL, email TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS mineral_notice_extra(
 task TEXT NOT NULL REFERENCES mineral_notice_target(task) ON DELETE CASCADE,
 email TEXT NOT NULL, PRIMARY KEY(task,email));
CREATE INDEX IF NOT EXISTS mineral_notice_extra_email ON mineral_notice_extra(lower(email));
CREATE TABLE IF NOT EXISTS mineral_plan_followup(
 task TEXT NOT NULL REFERENCES mineral_task(id) ON DELETE CASCADE,
 file_id TEXT NOT NULL, due TEXT NOT NULL, revision TEXT NOT NULL,
 phase TEXT NOT NULL CHECK(phase IN ('ACTIVE','CONFIRMED','PAUSED')),
 reminder TEXT NOT NULL DEFAULT '', PRIMARY KEY(task,file_id));
CREATE INDEX IF NOT EXISTS mineral_plan_next ON mineral_plan_followup(phase,due,task);
CREATE TABLE IF NOT EXISTS mineral_iqc_candidate(
 day TEXT NOT NULL, supplier TEXT NOT NULL, supplier_name TEXT NOT NULL, factory TEXT NOT NULL,
 matched_by TEXT NOT NULL CHECK(matched_by IN ('code','name')), synced_at TEXT NOT NULL,
 PRIMARY KEY(day,supplier,factory));
CREATE INDEX IF NOT EXISTS mineral_iqc_supplier ON mineral_iqc_candidate(supplier,day);
CREATE TABLE IF NOT EXISTS mineral_iqc_unmatched(
 day TEXT NOT NULL, supplier TEXT NOT NULL, supplier_name TEXT NOT NULL, factory TEXT NOT NULL,
 reason TEXT NOT NULL, synced_at TEXT NOT NULL,
 PRIMARY KEY(day,supplier,supplier_name,factory));
CREATE INDEX IF NOT EXISTS mineral_iqc_unmatched_supplier ON mineral_iqc_unmatched(supplier,day);
CREATE TABLE IF NOT EXISTS mineral_factory(
 task TEXT NOT NULL REFERENCES mineral_task(id), name TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
 note TEXT NOT NULL DEFAULT '', proof_id TEXT NOT NULL DEFAULT '', PRIMARY KEY(task,name));
CREATE TABLE IF NOT EXISTS mineral_blob(sha TEXT PRIMARY KEY,data BYTEA NOT NULL);
CREATE TABLE IF NOT EXISTS mineral_file(
 id TEXT PRIMARY KEY, task TEXT REFERENCES mineral_task(id), factory TEXT NOT NULL, kind TEXT NOT NULL, version TEXT NOT NULL,
 filename TEXT NOT NULL, sha TEXT NOT NULL REFERENCES mineral_blob(sha), created TEXT NOT NULL, active INTEGER NOT NULL,
 evaluated TEXT NOT NULL DEFAULT '', list_version TEXT NOT NULL DEFAULT '',
 declared_empty INTEGER NOT NULL DEFAULT 0,
 submitted INTEGER NOT NULL DEFAULT 0, replaces TEXT NOT NULL DEFAULT '', retired_at TEXT NOT NULL DEFAULT '',
 removal_plan TEXT NOT NULL DEFAULT '', submitted_plan TEXT NOT NULL DEFAULT '', plan_scope TEXT NOT NULL DEFAULT '',
 plan_due TEXT NOT NULL DEFAULT '', submitted_due TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS mineral_file_task ON mineral_file(task,active,factory,kind);
CREATE UNIQUE INDEX IF NOT EXISTS mineral_resource_version ON mineral_file(kind,version) WHERE task IS NULL;
DROP INDEX IF EXISTS mineral_resource_current;
CREATE INDEX IF NOT EXISTS mineral_resource_active ON mineral_file(kind,created DESC,id) WHERE task IS NULL AND active=1;
CREATE TABLE IF NOT EXISTS mineral_policy(id INTEGER PRIMARY KEY,mapping TEXT NOT NULL,exception_enabled INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS mineral_event(
 id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES mineral_task(id), at TEXT NOT NULL,actor TEXT NOT NULL,
 action TEXT NOT NULL, note TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS mineral_event_task ON mineral_event(task,at);
CREATE TABLE IF NOT EXISTS mineral_submission_snapshot(
    event_id TEXT NOT NULL REFERENCES mineral_event(id), file_id TEXT NOT NULL REFERENCES mineral_file(id),
    task TEXT NOT NULL REFERENCES mineral_task(id), sha TEXT NOT NULL REFERENCES mineral_blob(sha),
    factory TEXT NOT NULL, kind TEXT NOT NULL, version TEXT NOT NULL, filename TEXT NOT NULL,
    submitted_plan TEXT NOT NULL, submitted_due TEXT NOT NULL, plan_scope TEXT NOT NULL,
    list_version TEXT NOT NULL, evaluated TEXT NOT NULL, dispute_state TEXT NOT NULL,
    auto_passed INTEGER NOT NULL CHECK(auto_passed IN (0,1)), PRIMARY KEY(event_id,file_id));
CREATE INDEX IF NOT EXISTS mineral_snapshot_task ON mineral_submission_snapshot(task,event_id);
CREATE INDEX IF NOT EXISTS mineral_snapshot_file ON mineral_submission_snapshot(file_id);
CREATE INDEX IF NOT EXISTS mineral_snapshot_sha ON mineral_submission_snapshot(sha);

CREATE TABLE IF NOT EXISTS legacy_report_blob(
 sha TEXT PRIMARY KEY, byte_size BIGINT NOT NULL CHECK(byte_size>0), content BYTEA NOT NULL);
CREATE TABLE IF NOT EXISTS legacy_report(
 id TEXT PRIMARY KEY, category TEXT, owner_code TEXT, owner_name TEXT, expiry TEXT, old_status TEXT,
 captured_at TEXT NOT NULL, source_json TEXT NOT NULL, detail_json TEXT, report_number TEXT, registration TEXT, sample TEXT,
 filename TEXT, original_sha TEXT REFERENCES legacy_report_blob(sha), media_type TEXT);
CREATE INDEX IF NOT EXISTS legacy_report_owner ON legacy_report(owner_code);
CREATE INDEX IF NOT EXISTS legacy_report_expiry ON legacy_report(expiry,id);
CREATE TABLE IF NOT EXISTS legacy_report_part(
 report_id TEXT NOT NULL REFERENCES legacy_report(id), part_code TEXT NOT NULL,
 PRIMARY KEY(report_id,part_code));
CREATE INDEX IF NOT EXISTS legacy_report_part_code ON legacy_report_part(part_code,report_id);


CREATE TABLE IF NOT EXISTS rd_owner(
    employee TEXT PRIMARY KEY, display_name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rd_category(
    id TEXT PRIMARY KEY, code TEXT NOT NULL, category TEXT NOT NULL,
    owner TEXT REFERENCES rd_owner(employee), UNIQUE(code,category));
CREATE INDEX IF NOT EXISTS rd_category_owner ON rd_category(owner);
CREATE TABLE IF NOT EXISTS iam_directory_account (
    account_no TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    status INTEGER NOT NULL,
    source_created_at TEXT,
    source_updated_at TEXT
);
CREATE INDEX IF NOT EXISTS iam_directory_status ON iam_directory_account(status,account_no);
CREATE TABLE IF NOT EXISTS iam_directory_checkpoint (
    singleton INTEGER PRIMARY KEY CHECK (singleton=1),
    watermark_ms BIGINT NOT NULL,
    last_sync_at TEXT
);
INSERT INTO iam_directory_checkpoint(singleton,watermark_ms) VALUES (1,0)
    ON CONFLICT(singleton) DO NOTHING;
CREATE TABLE IF NOT EXISTS rd_review_rotation(
    singleton INTEGER PRIMARY KEY CHECK (singleton=1), last_reviewer TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS task_flow_counter(
    business_day TEXT PRIMARY KEY, last_number BIGINT NOT NULL CHECK (last_number>0));
CREATE TABLE IF NOT EXISTS task_flow_number(
    task_id BIGINT PRIMARY KEY REFERENCES task(id) ON DELETE CASCADE, flow_no TEXT NOT NULL UNIQUE);

-- Supplier business mail snapshots. Keep the original even if source records are later retired.
CREATE TABLE IF NOT EXISTS mail_ledger(
    id BIGSERIAL PRIMARY KEY, attempt_key TEXT NOT NULL,
    supplier TEXT NOT NULL, supplier_name TEXT NOT NULL, recipient TEXT NOT NULL,
    subject TEXT NOT NULL, body TEXT NOT NULL, attachments TEXT NOT NULL,
    kind TEXT NOT NULL, notice_count INTEGER NOT NULL CHECK (notice_count>0),
    created_at TEXT NOT NULL, sent_at TEXT, status TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS mail_ledger_once ON mail_ledger(attempt_key) WHERE status<>'未投递';
CREATE INDEX IF NOT EXISTS mail_ledger_status ON mail_ledger(status,created_at);
CREATE TABLE IF NOT EXISTS mail_ledger_notice(
    delivery_id BIGINT NOT NULL REFERENCES mail_ledger(id) ON DELETE CASCADE,
    notice_id BIGINT NOT NULL, kind TEXT NOT NULL, ref TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(delivery_id,notice_id));
CREATE INDEX IF NOT EXISTS mail_ledger_notice_lookup ON mail_ledger_notice(notice_id,kind,ref);

CREATE TABLE IF NOT EXISTS supplier_onboarding_pending(
    supplier TEXT PRIMARY KEY, signature TEXT NOT NULL, addresses TEXT NOT NULL, actor TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bulk_job(
    id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('onboarding','certification')),
    actor TEXT NOT NULL, actor_version INTEGER NOT NULL, title TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('preparing','preview','running','paused','done','cancelled','error')),
    revision INTEGER NOT NULL DEFAULT 1, created BIGINT NOT NULL, updated BIGINT NOT NULL,
    available BIGINT NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0,
    counts TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '{}',
    message TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS bulk_job_by_actor ON bulk_job(actor,kind,created DESC);
CREATE INDEX IF NOT EXISTS bulk_job_by_status ON bulk_job(status,available);
CREATE TABLE IF NOT EXISTS bulk_input(
    job TEXT PRIMARY KEY REFERENCES bulk_job(id) ON DELETE CASCADE, options TEXT NOT NULL, workbook BYTEA
);
CREATE TABLE IF NOT EXISTS bulk_entry(
    job TEXT NOT NULL REFERENCES bulk_job(id) ON DELETE CASCADE, line INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('ready','skipped','processing','success','failed','uncertain')),
    search_key TEXT NOT NULL, details TEXT NOT NULL, reason TEXT NOT NULL, result TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(job,line)
);
CREATE INDEX IF NOT EXISTS bulk_entry_by_state ON bulk_entry(job,state,line);
CREATE INDEX IF NOT EXISTS bulk_activation_queue ON bulk_entry(job,result,line) WHERE state='ready';

CREATE INDEX IF NOT EXISTS bulk_entry_in_progress ON bulk_entry(job,line) WHERE state='processing';
