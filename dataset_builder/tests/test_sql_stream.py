from src.sql_stream import iter_data_records

def test_sql_quote_multiline_and_done(tmp_path):
    p=tmp_path/"x.sql";p.write_text('insert into "public"."data"("id","task_id","transmission_id","type","data") values\n(\'1\',\'t\',\'1\',\'mission\',\'{"goal":"Bob\'\'s target"}\');\ninsert into "public"."data"("id","task_id","transmission_id","type","data") values (\'2\',\'t\',\'2\',\'[DONE]\',NULL);')
    rows=list(iter_data_records(p));assert rows[0].data=='{"goal":"Bob\'s target"}';assert rows[1].record_type=="[DONE]"

def test_large_environment(tmp_path):
    payload="A"*2_000_000;p=tmp_path/"x.sql";p.write_text(f'insert into "public"."data"("id","task_id","transmission_id","type","data") values (\'1\',\'t\',\'1\',\'environment\',\'{payload}\');')
    assert next(iter_data_records(p)).data==payload

