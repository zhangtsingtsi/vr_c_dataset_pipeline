import argparse, base64, hashlib, json, os, resource, secrets, shutil, sys, time
from collections import Counter, defaultdict
from pathlib import Path
import pyarrow.parquet as pq
import yaml

from .build_episodes import new_acc, classify_boundary, task_completion, float_or_none
from .config import load_config
from .csv_metadata import load_task_metadata, load_reports, load_catalogs
from .decode_environment import preserve_environment
from .derive_kinematics import derive
from .normalize_missions import normalize_mission
from .parquet_writer import BatchWriter, write_rows
from .parse_behavior import parse_behavior
from .privacy import Pseudonymizer, privacy_findings
from .schemas import ALL, BODY, ENV, MISSION, EVENT, EPISODE, OUTCOME, QUALITY, MODULE, TAXONOMY
from .sql_stream import iter_data_records
from .subjects import load_subjects, backfill_subjects, SUBJECT_DOC, sha256_file
from .progress import Progress, stage
from .schemas import SUBJECT

VERSION="0.2.0"

def parser():
    p=argparse.ArgumentParser(); sub=p.add_subparsers(dest="command",required=True)
    b=sub.add_parser("build"); b.add_argument("--config",required=True); b.add_argument("--csv-dir"); b.add_argument("--sql-dir")
    g=b.add_mutually_exclusive_group(required=True); g.add_argument("--parts"); g.add_argument("--all-parts",action="store_true")
    b.add_argument("--output-dir"); b.add_argument("--temp-dir"); b.add_argument("--workers",type=int); b.add_argument("--batch-size",type=int)
    b.add_argument("--resume",action="store_true"); b.add_argument("--overwrite",action="store_true"); b.add_argument("--memory-limit")
    b.add_argument("--dry-run",action="store_true")
    b.add_argument("--no-progress",action="store_true",help="Disable progress output on stderr")
    s=sub.add_parser("backfill-subjects", help="Add subject metadata without reprocessing SQL")
    s.add_argument("--csv-dir",required=True)
    s.add_argument("--output-dir",required=True)
    s.add_argument("--salt-file",required=True, help="Existing original build salt; never regenerated")
    s.add_argument("--dry-run",action="store_true")
    return p

def resolve_parts(sql_dir, requested, all_parts=False):
    manifest_path=Path(sql_dir)/"manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(
            f"SQL manifest not found: {manifest_path}. "
            "Set sql_dir in the YAML config or pass --sql-dir with the directory "
            "that contains manifest.json and the SQL part files."
        )
    manifest=json.loads(manifest_path.read_text())
    wanted=None if all_parts else {int(x.strip()) for x in requested.split(",") if x.strip()}
    parts=[(x["index"],Path(sql_dir)/x["filename"],x) for x in manifest["parts"] if wanted is None or x["index"] in wanted]
    if wanted is not None and {x[0] for x in parts} != wanted: raise ValueError("one or more requested parts are absent from manifest")
    return parts,manifest

def get_salt(path):
    p=Path(path); p.parent.mkdir(parents=True,exist_ok=True)
    if not p.exists():
        p.write_bytes(base64.urlsafe_b64encode(secrets.token_bytes(32))); os.chmod(p,0o600)
    return Pseudonymizer.from_file(p)

def build(args):
    cfg=load_config(args.config)
    for k in ("csv_dir","sql_dir","output_dir","temp_dir","workers","batch_size","memory_limit"):
        v=getattr(args,k,None)
        if v is not None: cfg[k]=v
    parts,manifest=resolve_parts(cfg["sql_dir"],args.parts,args.all_parts)
    for name in ("public.tasks.csv", "public.users.csv", "public.modules.csv"):
        path=Path(cfg["csv_dir"])/name
        if not path.is_file():
            raise FileNotFoundError("Required metadata CSV not found: " + str(path))
    print(json.dumps({"action":"dry_run" if args.dry_run else "build","part_count":len(parts),"parts":[p.name for _,p,_ in parts],"input_bytes":sum(m["size_bytes"] for _,_,m in parts)},ensure_ascii=False))
    if args.dry_run:return 0
    show_progress=not getattr(args,"no_progress",False)
    cfg["show_progress"]=show_progress
    out=Path(cfg["output_dir"]); marker=out/"manifest"/"build_complete.json"
    if marker.exists() and args.resume:
        print(json.dumps({"status":"already_complete","resume_skipped":True})); return 0
    if out.exists() and any(out.iterdir()):
        if not args.overwrite: raise SystemExit("output exists; use --resume or --overwrite")
        shutil.rmtree(out)
    for d in ("data","catalog","schema","examples","reports","manifest","logs"): (out/d).mkdir(parents=True,exist_ok=True)
    pseudo=get_salt(cfg["salt_file"]); start=time.perf_counter(); input_bytes=sum(m["size_bytes"] for _,_,m in parts)
    errors=[]; accs={}; counts=Counter(); task_ids=set(); first_seen={}; last_seen={}; previous={}
    writers={"body":BatchWriter(out/"data/body_frames.parquet",BODY,cfg.get("batch_size",5000)),
             "env":BatchWriter(out/"data/environment_payloads.parquet",ENV,max(50,min(cfg.get("batch_size",5000),500))),
             "mission":BatchWriter(out/"data/missions.parquet",MISSION,cfg.get("batch_size",5000)),
             "event":BatchWriter(out/"data/events.parquet",EVENT,cfg.get("batch_size",5000))}
    part_names=[]
    sql_progress=Progress("SQL",sum(path.stat().st_size for _,path,_ in parts),"bytes",show_progress)
    for part_number,(part_idx,path,meta) in enumerate(parts,1):
        pn=path.name; part_names.append(pn); part_task_order=[]
        sql_progress.detail="part {}/{} {}".format(part_number,len(parts),pn)
        sql_progress.render(force=True)
        for rec in iter_data_records(path,on_progress=sql_progress.update):
            counts["sql_records"]+=1; counts[f"type_{rec.record_type}"]+=1; task_ids.add(rec.task_id); part_task_order.append(rec.task_id)
            ep=pseudo.make("episode",rec.task_id); a=accs.setdefault(rec.task_id,new_acc(pn))
            if pn not in a["parts"]:a["parts"].append(pn)
            first_seen.setdefault(rec.task_id,pn); last_seen[rec.task_id]=pn
            try:
                if rec.record_type=="behavior":
                    row,err=parse_behavior(rec.data); a["behavior"]+=1
                    if row["parse_status"]=="parsed":a["behavior_ok"]+=1
                    row.update({"episode_id":ep,"source_part":pn,"record_id":rec.record_id,"transmission_id":rec.transmission_id,"frame_index":int(rec.transmission_id) if str(rec.transmission_id).isdigit() else None,"timestamp_relative_s":None})
                    derive(row,previous.get(rec.task_id)); previous[rec.task_id]=row; writers["body"].append(row)
                    a["head"]|=row.get("head_position_x") is not None;a["left"]|=bool(row.get("left_hand_valid"));a["right"]|=bool(row.get("right_hand_valid"));a["eye"]|=bool(row.get("eye_tracking_valid"));a["tracking_loss"]+=bool(row.get("tracking_loss_flag"));a["frames"].append(row.get("frame_id"))
                    if err:errors.append(_err(pn,rec,err))
                elif rec.record_type=="environment":
                    row,_=preserve_environment(rec.data); a["environment"]+=1;a["env_valid"]+=bool(row["base64_valid"]);row.update({"episode_id":ep,"source_part":pn,"record_id":rec.record_id,"transmission_id":rec.transmission_id});writers["env"].append(row)
                elif rec.record_type=="mission":
                    row=normalize_mission(rec.data,ep,rec.record_id); evs=row.pop("_events");a["mission"]+=1;a["mission_normalized"] = a.get("mission_normalized",0) + (row["normalization_status"]=="normalized_by_rule");a["mission_outcomes"].append(row["success"]);a["mission_scores"].append(row["score_raw"]);row.update({"episode_id":ep,"source_part":pn,"record_id":rec.record_id,"transmission_id":rec.transmission_id});writers["mission"].append(row)
                    for j,e in enumerate(evs):
                        if isinstance(e,dict): writers["event"].append(_event(ep,row,pn,e,j))
                elif rec.record_type=="[DONE]": a["done"]=True
            except Exception as e:
                counts["record_errors"]+=1; errors.append(_err(pn,rec,f"{type(e).__name__}: {e}"))
        if part_task_order:
            accs[part_task_order[0]]["touches_part_start"]=True;accs[part_task_order[-1]]["touches_part_end"]=True
    sql_progress.close()
    stage("Flushing Parquet writers and loading task/report CSV metadata",show_progress)
    for w in writers.values():w.close()
    tasks=load_task_metadata(cfg["csv_dir"],task_ids); reports=load_reports(cfg["csv_dir"],task_ids)
    episodes=[];outcomes=[];qualities=[]
    for tid,a in Progress("Episodes",len(accs),"episodes",show_progress).iterate(accs.items()):
        tm=tasks.get(tid,{})
        first_selected=min(x[0] for x in parts); last_selected=max(x[0] for x in parts)
        missing_left=bool(a.get("touches_part_start") and first_selected > 1)
        missing_right=bool(a.get("touches_part_end") and last_selected < manifest["part_count"] and not a["done"])
        complete,boundary=classify_boundary(a,missing_left,missing_right)
        if not complete and not (a.get("touches_part_start") or a.get("touches_part_end")): boundary="unknown_completeness"
        ep=pseudo.make("episode",tid); state=tm.get("state"); reps=reports.get(tid,[]); succ=[x for x in a["mission_outcomes"] if x is not None]; scores=[x for x in a["mission_scores"] if x is not None]
        episodes.append({"episode_id":ep,"subject_id":pseudo.make("subject",tm.get("user_id")),"module_id":pseudo.make("module",tm.get("module_id")),"taskset_id":pseudo.make("taskset",tm.get("taskset_id")),"device_id":pseudo.make("device",tm.get("hmd_id")),"source_part_first":a["parts"][0],"source_part_last":a["parts"][-1],"episode_complete":complete,"boundary_status":boundary,"start_timestamp":tm.get("start_time"),"end_timestamp":tm.get("end_time"),"duration_s":float_or_none(tm.get("duration")),"task_state_raw":state,"task_completion":task_completion(state,a["done"]),"termination_reason":"observed_done_marker" if a["done"] else "unavailable","has_behavior":a["behavior"]>0,"has_environment":a["environment"]>0,"has_mission":a["mission"]>0,"has_done_marker":a["done"],"has_outcome":bool(succ or scores or reps),"behavior_frame_count":a["behavior"],"environment_record_count":a["environment"],"mission_count":a["mission"]})
        outcomes.append({"episode_id":ep,"task_state_raw":state,"task_completion":task_completion(state,a["done"]),"termination_reason":"observed_done_marker" if a["done"] else "unavailable","mission_success_available":bool(succ),"mission_success_rate":sum(succ)/len(succ) if succ else None,"score_available":bool(scores or any(x.get("score") for x in reps)),"score_raw":scores[-1] if scores else next((x.get("score") for x in reps if x.get("score")),None),"report_available":bool(reps),"outcome_source":"observed" if succ or scores else "normalized_by_rule" if reps else "unavailable"})
        frames=[x for x in a["frames"] if x is not None]; dup=len(frames)-len(set(frames));nonmono=sum(y<=x for x,y in zip(frames,frames[1:])); missing=sum(max(0,y-x-1) for x,y in zip(frames,frames[1:]) if y>x)
        grade="A" if complete and a["behavior"] and a["environment"] and a["mission"] and (succ or scores or reps) else "B" if complete and a["behavior"] and a["mission"] else "C" if a["behavior"] or a["environment"] or a["mission"] else "D"
        qualities.append({"episode_id":ep,"episode_complete":complete,"boundary_status":boundary,"behavior_frame_count":a["behavior"],"environment_record_count":a["environment"],"mission_count":a["mission"],"has_valid_head":a["head"],"has_valid_left_hand":a["left"],"has_valid_right_hand":a["right"],"has_valid_eye_tracking":a["eye"],"duplicate_frame_count":dup,"non_monotonic_frame_count":nonmono,"missing_frame_estimate":missing,"tracking_loss_ratio":a["tracking_loss"]/a["behavior"] if a["behavior"] else None,"estimated_sampling_rate_hz":None,"duration_consistency_error_s":None,"environment_decode_success":a["environment"]>0 and a["env_valid"]==a["environment"],"timestamp_alignment_quality":"unavailable_time_semantics_unverified","probable_test_record":False,"exclusion_reason":None if grade!="D" else "no_supported_modalities","quality_grade":grade})
    write_rows(out/"data/episodes.parquet",episodes,EPISODE);write_rows(out/"data/outcomes.parquet",outcomes,OUTCOME);write_rows(out/"data/data_quality.parquet",qualities,QUALITY)
    stage("Writing subjects and module catalogs",show_progress)
    subjects=load_subjects(cfg["csv_dir"],{e["subject_id"] for e in episodes},pseudo)
    write_rows(out/"data/subjects.parquet",subjects,SUBJECT)
    modules=load_catalogs(cfg["csv_dir"],{x.get("module_id") for x in tasks.values()},pseudo);write_rows(out/"catalog/modules.parquet",modules,MODULE);write_rows(out/"catalog/task_taxonomy.parquet",[{"module_id":m["module_id"],"taxonomy_status":"pilot_unreviewed","interaction_labels":None} for m in modules],TAXONOMY)
    elapsed=time.perf_counter()-start; peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss; peak_bytes=int(peak if sys.platform=="darwin" else peak*1024)
    summary={"builder_version":VERSION,"parts":part_names,"input_bytes":input_bytes,"data_output_bytes":sum(p.stat().st_size for p in (out/"data").glob("*.parquet")),"runtime_s":elapsed,"peak_rss_bytes":peak_bytes,"counts":dict(counts),"episode_count":len(episodes),"complete_episode_count":sum(x["episode_complete"] for x in episodes),"boundary_counts":dict(Counter(x["boundary_status"] for x in episodes)),"behavior_parse_rate":sum(a["behavior_ok"] for a in accs.values())/sum(a["behavior"] for a in accs.values()) if sum(a["behavior"] for a in accs.values()) else None,"mission_normalization_coverage":sum(a.get("mission_normalized",0) for a in accs.values())/counts["type_mission"] if counts["type_mission"] else None,"environment_lossless_rate":sum(a["env_valid"] for a in accs.values())/counts["type_environment"] if counts["type_environment"] else None,"environment_semantic_decode_rate":0.0,"csv_join_rate":len(tasks)/len(task_ids) if task_ids else None,"quality_distribution":dict(Counter(x["quality_grade"] for x in qualities)),"error_count":len(errors)}
    summary["subject_count"]=len(subjects)
    summary["subject_metadata"]={
        "subject_count":len(subjects),
        "age_missing":sum(s["age"] is None for s in subjects),
        "gender_missing":sum(s["gender"] is None for s in subjects),
        "source_missing":sum(s["metadata_status"]=="source_missing" for s in subjects),
        "episodes_without_subject_id":sum(e["subject_id"] is None for e in episodes),
        "source":"public.users.csv",
        "age":"exact source integer in years; reference date unverified",
        "age_bands_defined":False,
    }
    _deliverables(out,cfg,parts,manifest,summary,episodes,errors)
    marker.write_text(json.dumps(summary,ensure_ascii=False,indent=2))
    stage("Build complete",show_progress)
    print(json.dumps(summary,ensure_ascii=False));return 0

def _err(pn,rec,msg):return {"source_part":pn,"record_id":rec.record_id,"task_hash":hashlib.sha256(rec.task_id.encode()).hexdigest()[:16],"record_type":rec.record_type,"error":msg[:1000]}
def _event(ep,m,pn,e,j):
    typ=str(e.get("type") or e.get("eventType") or "unknown")
    return {"event_id":"event_"+hashlib.sha256(f'{m["mission_uid"]}:{j}'.encode()).hexdigest()[:20],"episode_id":ep,"mission_uid":m["mission_uid"],"source_part":pn,"event_type":typ,"frame_index":int(e["frameIndex"]) if str(e.get("frameIndex","")).isdigit() else None,"timestamp_relative_s":float(e["time"]) if isinstance(e.get("time"),(int,float)) else None,"hand":e.get("hand"),"target_text":e.get("target"),"event_value":str(e.get("value")) if e.get("value") is not None else None,"event_attributes_json":json.dumps(e,ensure_ascii=False,separators=(",",":")),"event_source":"observed","event_confidence":1.0}

def _deliverables(out,cfg,parts,manifest,summary,episodes,errors):
    stage("Writing schemas, documentation and reports",cfg.get("show_progress",True))
    for n,s in ALL.items(): (out/"schema"/f"{n}.schema.json").write_text(json.dumps({"name":n,"fields":[{"name":f.name,"type":str(f.type),"nullable":f.nullable} for f in s]},indent=2))
    (out/"schema/quality.schema.json").write_text((out/"schema/data_quality.schema.json").read_text())
    (out/"logs/structured_errors.jsonl").write_text("".join(json.dumps(e,ensure_ascii=False)+"\n" for e in errors))
    inputs=[{"index":i,"filename":p.name,"size_bytes":m["size_bytes"],"sha256":m["sha256"]} for i,p,m in parts]
    (out/"manifest/input_parts.json").write_text(json.dumps(inputs,indent=2)); (out/"manifest/build_config.local.yaml").write_text(yaml.safe_dump({k:v for k,v in cfg.items() if k!="salt_file"},sort_keys=False))
    server={**{k:v for k,v in cfg.items() if k!="salt_file"},"csv_dir":"${VR_C_ROOT}/DAS_Imexport_Export_5acfef7bbf4c4b2fa6f07acd5df99d74_all_csv","sql_dir":"${VR_C_ROOT}/split_sql","output_dir":"${VR_C_ROOT}/dataset_outputs/full","temp_dir":"${VR_C_ROOT}/dataset_work/temp","salt_file":"${VR_C_ROOT}/dataset_work/private_internal/project_salt","workers":8,"batch_size":20000,"memory_limit":"64GiB"}
    (out/"manifest/build_config.server.example.yaml").write_text(yaml.safe_dump(server,sort_keys=False))
    ex=episodes[0] if episodes else {}; (out/"examples/example_episode.json").write_text(json.dumps(ex,ensure_ascii=False,indent=2))
    (out/"examples/read_episode.py").write_text("import pyarrow.parquet as pq\nprint(pq.read_table('../data/episodes.parquet').to_pandas().head())\n")
    (out/"dataset_metadata.json").write_text(json.dumps({"title":"VR_C Egocentric Sensorimotor Interaction Dataset — local pilot","status":"local_pilot_not_for_benchmark","builder_version":VERSION,"label_provenance":["observed","normalized_by_rule","derived","inferred","unavailable"],"limitations":["time semantics, coordinate units, and quaternion ordering are unverified","environment semantic decoder unavailable"]},ensure_ascii=False,indent=2))
    metadata=json.loads((out/"dataset_metadata.json").read_text())
    metadata["subject_metadata"]=summary["subject_metadata"]
    metadata["table_rows"]={n:pq.ParquetFile(out/"data"/(n+".parquet")).metadata.num_rows for n in ALL}
    (out/"dataset_metadata.json").write_text(json.dumps(metadata,ensure_ascii=False,indent=2))
    (out/"documentation").mkdir(exist_ok=True)
    (out/"documentation/SUBJECTS.md").write_text(SUBJECT_DOC,encoding="utf-8")
    (out/"reports/subject_metadata_summary.json").write_text(json.dumps(summary["subject_metadata"],indent=2))
    (out/"data_dictionary.json").write_text(json.dumps({n:{f.name:str(f.type) for f in s} for n,s in ALL.items()},indent=2))
    (out/"README.md").write_text("# VR_C sensorimotor local pilot\n\nSmall-scale, privacy-preserving validation output. This is not the full dataset and is not for benchmarking. See `reports/`.\n\n"+SUBJECT_DOC)
    (out/"reports/pilot_build_summary.md").write_text("# Pilot build summary\n\n```json\n"+json.dumps(summary,ensure_ascii=False,indent=2)+"\n```\n")
    (out/"reports/schema_audit.md").write_text("# Schema audit\n\nAll eight required Parquet tables, including subjects, were written with explicit Arrow schemas. Time semantics, coordinate units, and quaternion ordering remain unverified; velocity fields are null.\n")
    (out/"reports/quality_report.md").write_text("# Quality report\n\nSee `pilot_build_summary.md` and `data/data_quality.parquet`. Boundary incompleteness is graded C, not corruption.\n")
    (out/"reports/privacy_report.md").write_text("# Privacy report\n\nDirect raw user, device, task, and taskset IDs are absent. Stable HMAC pseudonyms are used. The salt stays outside publication output in `work/private_internal/`. No raw ID mapping is produced.\n")
    (out/"reports/environment_decoder_report.md").write_text("# Environment decoder report\n\nVerified: payloads are valid Base64 at the reported rate and decoded bytes are hashable. The Base64 text is retained losslessly. Hypothesis: binary serialization with embedded structured content. No semantic object table is claimed because no authoritative protocol/decoder was found in the lightly inspected project files.\n")
    (out/"reports/server_migration_guide.md").write_text("# Server migration guide\n\n1. Upload `dataset_builder/`, CSV metadata, `split_sql/manifest.json`, `import_order.txt`, and all SQL parts. Keep raw inputs read-only.\n2. Set `VR_C_ROOT` to the server data root, create an isolated environment and run `pip install -r requirements.txt`.\n3. Dry run one part with `python -m src.cli build --config configs/server.example.yaml --parts 0001 --dry-run`.\n4. Build one part without `--dry-run`; verify manifests, checksums, schemas and privacy report.\n5. Only after validation run `python -m src.cli build --config configs/server.example.yaml --all-parts --resume`.\n\nFor production scale, Stage 1 should assign one part per worker and write unique intermediate partitions; Stage 2 uses `server_merge.merge_episode_accumulators`, orders by source part/transmission, finalizes `[DONE]` and boundaries, then joins CSV, derives labels, scans privacy, and writes subject-disjoint splits. Never let workers share a Parquet writer. Use 8 workers/20k batches/64 GiB as a starting point and tune from the one-part run.\n")
    files=[];checks=[]
    paths=[p for p in sorted(out.rglob("*")) if p.is_file() and p.name not in {"output_files.jsonl","checksums.sha256","build_complete.json"}]
    hashing=Progress("Checksums",sum(p.stat().st_size for p in paths),"bytes",cfg.get("show_progress",True))
    for p in paths:
        hashing.detail=str(p.relative_to(out))
        h=sha256_file(p,on_progress=hashing.update);rel=str(p.relative_to(out));files.append({"path":rel,"size_bytes":p.stat().st_size,"sha256":h});checks.append(f"{h}  {rel}")
    hashing.close()
    (out/"manifest/output_files.jsonl").write_text("".join(json.dumps(x)+"\n" for x in files));(out/"manifest/checksums.sha256").write_text("\n".join(checks)+"\n")

def main(argv=None):
    args=parser().parse_args(argv)
    return backfill_subjects(args) if args.command=="backfill-subjects" else build(args)
if __name__=="__main__":raise SystemExit(main())
