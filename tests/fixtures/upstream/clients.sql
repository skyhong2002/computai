CREATE TABLE orchestration_v2_projection_runs(run_id,completed_at,provider_instance_id,provider,status);
INSERT INTO orchestration_v2_projection_runs VALUES
(1,'TIME','antigravity','antigravity','failed'),(2,'TIME','codex-proxy','codex','completed'),
(3,'TIME','codex','codex','cancelled'),(4,'TIME','claudeAgent','claude','completed');
CREATE TABLE orchestration_v2_projection_turn_items(run_id,type,ordinal,payload_json);
INSERT INTO orchestration_v2_projection_turn_items VALUES(1,'error',1,'{"failure":{"code":"RESOURCE_EXHAUSTED","message":"DO-NOT-EXPORT"}}');
CREATE TABLE messages(timestamp,role,finish_reason);
INSERT INTO messages VALUES(EPOCH,'assistant','stop');
CREATE TABLE message(time_created,data);
INSERT INTO message VALUES(EPOCH*1000,'{"role":"assistant","error":{"name":"api_error_503"}}');
CREATE TABLE logs(ts,target,level,feedback_log_body);
INSERT INTO logs VALUES(EPOCH,'codex_core::responses_retry','WARN','overloaded');
ALTER TABLE orchestration_v2_projection_runs ADD COLUMN requested_at;
ALTER TABLE orchestration_v2_projection_runs ADD COLUMN provider_thread_id;
UPDATE orchestration_v2_projection_runs SET requested_at='TIME', provider_thread_id=run_id;
CREATE TABLE orchestration_v2_projection_provider_threads(provider_thread_id PRIMARY KEY,payload_json);
INSERT INTO orchestration_v2_projection_provider_threads VALUES(2,'{"nativeThreadRef":{"nativeId":"private-thread"}}');
CREATE TABLE orchestration_v2_projection_run_attempts(run_id,attempt_ordinal);
INSERT INTO orchestration_v2_projection_turn_items VALUES(1,'error',2,'{"failure":{"code":"responseStreamDisconnected"}}');
ALTER TABLE logs ADD COLUMN thread_id;
UPDATE logs SET thread_id='private-thread';
ALTER TABLE messages ADD COLUMN session_id;
UPDATE messages SET session_id=1;
CREATE TABLE sessions(id,source,ended_at,end_reason,api_call_count,input_tokens);
INSERT INTO sessions VALUES(1,'discord',NULL,NULL,2,50),(2,'cron',EPOCH,'cron_incomplete_no_output',3,20),(3,'cron',EPOCH,'cron_complete',0,0);
