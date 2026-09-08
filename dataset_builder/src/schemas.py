import pyarrow as pa

S = pa.string(); I = pa.int64(); F = pa.float64(); B = pa.bool_()
def schema(spec): return pa.schema([pa.field(k, v) for k, v in spec])

BODY = schema([(x, S) for x in ("episode_id","source_part","record_id","transmission_id")] +
 [("frame_id",I),("frame_index",I),("time_raw",F),("timestamp_relative_s",F),("delta_time_s",F),("tracking_type",S)] +
 [(x,F) for x in ("head_position_x","head_position_y","head_position_z","head_rotation_qx","head_rotation_qy","head_rotation_qz","head_rotation_qw")] +
 [("left_hand_valid",B)] + [(x,F) for x in ("left_hand_position_x","left_hand_position_y","left_hand_position_z","left_hand_rotation_qx","left_hand_rotation_qy","left_hand_rotation_qz","left_hand_rotation_qw")] +
 [("right_hand_valid",B)] + [(x,F) for x in ("right_hand_position_x","right_hand_position_y","right_hand_position_z","right_hand_rotation_qx","right_hand_rotation_qy","right_hand_rotation_qz","right_hand_rotation_qw")] +
 [("eye_tracking_supported",B),("eye_tracking_valid",B),("left_eye_openness",F),("right_eye_openness",F)] +
 [(x,F) for x in ("head_speed","left_hand_speed","right_hand_speed","head_angular_speed","left_hand_angular_speed","right_hand_angular_speed","interhand_distance")] +
 [("tracking_loss_flag",B),("parse_status",S)])
ENV = schema([(x,S) for x in ("episode_id","source_part","record_id","transmission_id","payload_base64","payload_sha256")] + [("decoded_byte_length",I),("base64_valid",B)] + [(x,S) for x in ("decode_status","decoder_version","format_hypothesis","error_message")])
MISSION = schema([(x,S) for x in ("episode_id","source_part","record_id","transmission_id","mission_uid")] + [("mission_index",I)] + [(x,S) for x in ("mission_id_raw","mission_type","goal_text","target_text")] + [("target_count",I),("difficulty_raw",S),("start_frame_index",I),("end_frame_index",I),("start_time_raw",F),("end_time_raw",F),("duration_s",F),("success",B),("outcome_class",S),("score_raw",S),("score_normalized",F),("accuracy",F),("hit_rate",F),("error_count",I),("timeout",B),("mission_schema_family",S),("normalization_status",S),("raw_payload_json",S)])
EVENT = schema([(x,S) for x in ("event_id","episode_id","mission_uid","source_part","event_type")] + [("frame_index",I),("timestamp_relative_s",F)] + [(x,S) for x in ("hand","target_text","event_value","event_attributes_json","event_source")] + [("event_confidence",F)])
EPISODE = schema([(x,S) for x in ("episode_id","subject_id","module_id","taskset_id","device_id","source_part_first","source_part_last")] + [("episode_complete",B),("boundary_status",S),("start_timestamp",S),("end_timestamp",S),("duration_s",F),("task_state_raw",S),("task_completion",S),("termination_reason",S)] + [(x,B) for x in ("has_behavior","has_environment","has_mission","has_done_marker","has_outcome")] + [("behavior_frame_count",I),("environment_record_count",I),("mission_count",I)])
OUTCOME = schema([(x,S) for x in ("episode_id","task_state_raw","task_completion","termination_reason")] + [("mission_success_available",B),("mission_success_rate",F),("score_available",B),("score_raw",S),("report_available",B),("outcome_source",S)])
QUALITY = schema([(x,S) for x in ("episode_id",)] + [("episode_complete",B),("boundary_status",S),("behavior_frame_count",I),("environment_record_count",I),("mission_count",I)] + [(x,B) for x in ("has_valid_head","has_valid_left_hand","has_valid_right_hand","has_valid_eye_tracking")] + [("duplicate_frame_count",I),("non_monotonic_frame_count",I),("missing_frame_estimate",I),("tracking_loss_ratio",F),("estimated_sampling_rate_hz",F),("duration_consistency_error_s",F),("environment_decode_success",B),("timestamp_alignment_quality",S),("probable_test_record",B),("exclusion_reason",S),("quality_grade",S)])
MODULE = schema([("module_id",S),("module_code",S),("package_name",S),("difficulty_raw",S),("planned_duration_raw",S),("effective_duration_raw",S)])
TAXONOMY = schema([("module_id",S),("taxonomy_status",S),("interaction_labels",S)])
SUBJECT = schema([("subject_id",S),("age",I),("gender",S),("metadata_status",S)])

ALL = {"episodes":EPISODE,"body_frames":BODY,"environment_payloads":ENV,"missions":MISSION,"events":EVENT,"outcomes":OUTCOME,"data_quality":QUALITY}
ALL["subjects"] = SUBJECT
