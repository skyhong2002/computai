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
