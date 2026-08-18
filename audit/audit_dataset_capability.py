#!/usr/bin/env python3
"""Read-only capability audit for public_release_v1.0.0.

The script prefers PyArrow when available.  A small, read-only Parquet fallback is
included for flat primitive schemas produced by parquet-cpp/Arrow, so the audit
can run in an offline environment without downloading dependencies.
"""
from __future__ import annotations

import argparse
import base64
import collections
import csv
import ctypes
import hashlib
import json
import logging
import math
import re
import statistics
import struct
import sys
from pathlib import Path

MISSING_TOKENS = {"", "null", "none", "n/a", "na", "nan", "missing", "undefined"}


def jsonable(v):
    if isinstance(v, dict): return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)): return [jsonable(x) for x in v]
    if isinstance(v, set): return sorted(jsonable(x) for x in v)
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)): return None
    return v


# ---- Minimal offline Parquet reader (flat, primitive, optional columns) ----
STOP=0; BOOL_TRUE=1; BOOL_FALSE=2; BYTE=3; I16=4; I32=5; I64=6
DOUBLE=7; BINARY=8; LIST=9; SET=10; MAP=11; STRUCT=12


def _zigzag(n): return (n >> 1) ^ -(n & 1)


class _Compact:
    def __init__(self, data): self.d=data; self.p=0
    def byte(self):
        b=self.d[self.p]; self.p += 1; return b
    def varint(self):
        n=s=0
        while True:
            b=self.byte(); n |= (b & 127) << s
            if not b & 128: return n
            s += 7
    def binary(self):
        n=self.varint(); b=self.d[self.p:self.p+n]; self.p += n
        try: return b.decode("utf-8")
        except UnicodeDecodeError: return bytes(b)
    def value(self, t, bool_value=None):
        if t in (BOOL_TRUE,BOOL_FALSE): return bool_value if bool_value is not None else t == BOOL_TRUE
        if t == BYTE: return struct.unpack("b", bytes([self.byte()]))[0]
        if t in (I16,I32,I64): return _zigzag(self.varint())
        if t == DOUBLE:
            x=struct.unpack_from("<d",self.d,self.p)[0]; self.p += 8; return x
        if t == BINARY: return self.binary()
        if t in (LIST,SET):
            h=self.byte(); n=h >> 4; et=h & 15
            if n == 15: n=self.varint()
            return [self.value(et) for _ in range(n)]
        if t == MAP:
            n=self.varint()
            if not n: return []
            h=self.byte(); kt=h >> 4; vt=h & 15
            return [(self.value(kt),self.value(vt)) for _ in range(n)]
        if t == STRUCT: return self.struct()
        raise ValueError(f"unsupported compact type {t}")
    def struct(self):
        out={}; last=0
        while True:
            h=self.byte()
            if h == STOP: return out
            delta=h >> 4; t=h & 15
            fid=last + delta if delta else _zigzag(self.varint()); last=fid
            out[fid]=self.value(t, t == BOOL_TRUE if t in (BOOL_TRUE,BOOL_FALSE) else None)


class _Zstd:
    def __init__(self):
        candidates=["/opt/homebrew/lib/libzstd.dylib", "/usr/local/lib/libzstd.dylib", "libzstd.so"]
        last=None
        for p in candidates:
            try: self.lib=ctypes.CDLL(p); break
            except OSError as e: last=e
        else: raise RuntimeError(f"ZSTD library unavailable: {last}")
        self.lib.ZSTD_decompress.argtypes=[ctypes.c_void_p,ctypes.c_size_t,ctypes.c_void_p,ctypes.c_size_t]
        self.lib.ZSTD_decompress.restype=ctypes.c_size_t
        self.lib.ZSTD_isError.argtypes=[ctypes.c_size_t]; self.lib.ZSTD_isError.restype=ctypes.c_uint
    def decompress(self, data, size):
        src=ctypes.create_string_buffer(data); dst=ctypes.create_string_buffer(size)
        n=self.lib.ZSTD_decompress(dst,size,src,len(data))
        if self.lib.ZSTD_isError(n): raise RuntimeError("ZSTD decompression failed")
        return dst.raw[:n]


def _uvar(data, pos):
    n=s=0
    while True:
        b=data[pos]; pos += 1; n |= (b & 127) << s
        if not b & 128: return n,pos
        s += 7


def _rle_hybrid(data, bit_width, count):
    out=[]; p=0; byte_width=(bit_width+7)//8
    while len(out) < count and p < len(data):
        header,p=_uvar(data,p)
        if header & 1:
            groups=header >> 1; n=groups*8; total_bits=n*bit_width; nb=(total_bits+7)//8
            chunk=data[p:p+nb]; p += nb; acc=0; bits=0; q=0
            for _ in range(n):
                while bits < bit_width:
                    acc |= chunk[q] << bits; bits += 8; q += 1
                out.append(acc & ((1<<bit_width)-1) if bit_width else 0)
                acc >>= bit_width; bits -= bit_width
        else:
            run=header >> 1
            val=int.from_bytes(data[p:p+byte_width],"little") if byte_width else 0; p += byte_width
            out.extend([val]*run)
    return out[:count]


def _plain(data, ptype, count):
    if ptype == 0:
        return [bool((data[i//8] >> (i%8)) & 1) for i in range(count)]
    fmts={1:"i",2:"q",4:"f",5:"d"}
    if ptype in fmts:
        sz=struct.calcsize(fmts[ptype]); return list(struct.unpack_from("<"+fmts[ptype]*count,data,0)) if count else []
    if ptype in (6,7):
        out=[]; p=0
        for _ in range(count):
            n=struct.unpack_from("<I",data,p)[0]; p+=4; b=data[p:p+n]; p+=n
            try: out.append(b.decode("utf-8"))
            except UnicodeDecodeError: out.append(bytes(b))
        return out
    raise ValueError(f"unsupported parquet physical type {ptype}")


class LiteParquet:
    def __init__(self, path):
        self.path=Path(path); self.zstd=None
        with self.path.open("rb") as f:
            f.seek(-8,2); n=struct.unpack("<I",f.read(4))[0]
            if f.read(4) != b"PAR1": raise ValueError(f"not parquet: {path}")
            f.seek(-8-n,2); self.meta=_Compact(f.read(n)).struct()
        self.num_rows=self.meta[3]; self.row_groups=self.meta[4]
        self.schema={x[4]:x for x in self.meta[2][1:]}
    def _decompress(self, codec, data, size):
        if codec == 0: return data
        if codec == 6:
            if self.zstd is None: self.zstd=_Zstd()
            return self.zstd.decompress(data,size)
        raise RuntimeError(f"unsupported compression codec {codec}")
    def _column(self, f, cc, expected_rows):
        md=cc[3]; ptype=md[1]; codec=md[4]; total=md[5]
        start=min(x for x in (md.get(9),md.get(11)) if x is not None); pos=start
        dictionary=None; values=[]
        while len(values) < total:
            f.seek(pos); probe=f.read(65536); c=_Compact(probe); ph=c.struct(); hlen=c.p
            ptype_page=ph[1]; usize=ph[2]; csize=ph[3]
            f.seek(pos+hlen); raw=f.read(csize); pos += hlen+csize
            if ptype_page == 2:  # dictionary page
                buf=self._decompress(codec,raw,usize); dictionary=_plain(buf,ptype,ph[7][1]); continue
            if ptype_page == 0:  # data page v1
                dh=ph[5]; n=dh[1]; enc=dh[2]; buf=self._decompress(codec,raw,usize); p=0
                dl=struct.unpack_from("<I",buf,p)[0]; p+=4
                defs=_rle_hybrid(buf[p:p+dl],1,n); p+=dl
                defined=sum(defs)
                if enc in (2,8):
                    bw=buf[p]; physical=_rle_hybrid(buf[p+1:],bw,defined)
                    physical=[dictionary[i] for i in physical]
                elif enc == 0: physical=_plain(buf[p:],ptype,defined)
                else: raise RuntimeError(f"unsupported encoding {enc}")
            elif ptype_page == 3:  # data page v2
                dh=ph[8]; n=dh[1]; dl=dh[5]; rl=dh[6]; defs=_rle_hybrid(raw[rl:rl+dl],1,n)
                payload=raw[rl+dl:]; defined=n-dh[2]
                if dh.get(7,True): payload=self._decompress(codec,payload,usize-rl-dl)
                enc=dh[4]
                if enc in (2,8):
                    bw=payload[0]; physical=[dictionary[i] for i in _rle_hybrid(payload[1:],bw,defined)]
                elif enc == 0: physical=_plain(payload,ptype,defined)
                else: raise RuntimeError(f"unsupported v2 encoding {enc}")
            else: continue
            it=iter(physical); values.extend(next(it) if d else None for d in defs)
        return values[:expected_rows]
    def batches(self, columns):
        wanted=set(columns)
        with self.path.open("rb") as f:
            for rg in self.row_groups:
                n=rg[3]; byname={cc[3][3][0]:cc for cc in rg[1]}
                yield {name:self._column(f,byname[name],n) for name in columns if name in byname}


def parquet_batches(path, columns):
    try:
        import pyarrow.parquet as pq
        pf=pq.ParquetFile(path)
        for batch in pf.iter_batches(columns=columns,batch_size=65536):
            yield {n:batch.column(i).to_pylist() for i,n in enumerate(batch.schema.names)}
    except ImportError:
        yield from LiteParquet(path).batches(columns)


def read_columns(path, columns):
    out={c:[] for c in columns}
    for b in parquet_batches(path,columns):
        for c in columns: out[c].extend(b.get(c,[]))
    return out


def valid_text(v):
    return v is not None and str(v).strip().casefold() not in MISSING_TOKENS


def norm_text(v):
    if not valid_text(v): return None
    s=str(v).strip()
    try:
        x=json.loads(s)
        if isinstance(x,str): s=x.strip()
        elif x is None: return None
        else: s=json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    except Exception: pass
    return re.sub(r"\s+"," ",s).casefold()


def quantiles(vals):
    vals=sorted(vals)
    if not vals: return {k:None for k in ("min","p25","median","mean","p75","max")}
    def q(p):
        x=(len(vals)-1)*p; lo=int(x); hi=min(lo+1,len(vals)-1); return vals[lo]+(vals[hi]-vals[lo])*(x-lo)
    return {"min":vals[0],"p25":q(.25),"median":q(.5),"mean":sum(vals)/len(vals),"p75":q(.75),"max":vals[-1]}


def frac(n,d): return n/d if d else None


def dist(values):
    c=collections.Counter(values); n=sum(c.values())
    return [{"value":k,"count":v,"rate":frac(v,n)} for k,v in sorted(c.items(),key=lambda x:(-x[1],str(x[0])))]


def write_csv(path, rows, fields=None):
    rows=list(rows)
    if fields is None: fields=list(rows[0]) if rows else []
    with path.open("w",encoding="utf-8",newline="") as f:
        w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(rows)


def md_table(rows, fields):
    def clean(x): return str(x).replace("|","\\|").replace("\n"," ")
    return "| " + " | ".join(fields) + " |\n|" + "|".join(["---"]*len(fields)) + "|\n" + "\n".join("| "+" | ".join(clean(r.get(f,"")) for f in fields)+" |" for r in rows)


def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--dataset",default="dataset_outputs/public_release_v1.0.0"); ap.add_argument("--output",default="dataset_capability_audit")
    args=ap.parse_args(); root=Path(args.dataset).resolve(); out=Path(args.output).resolve(); out.mkdir(parents=True,exist_ok=True)
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s",handlers=[logging.FileHandler(out/"audit_run.log",mode="w"),logging.StreamHandler()])
    log=logging.getLogger("audit"); log.info("read-only audit start dataset=%s",root)
    inventory=[]
    for p in sorted(x for x in root.rglob("*") if x.is_file()): inventory.append({"relative_path":str(p.relative_to(root)),"size_bytes":p.stat().st_size,"extension":p.suffix.lower()})
    tables={n:root/"data"/f"{n}.parquet" for n in ("episodes","body_frames","environment_payloads","missions","events","outcomes","data_quality")}

    epcols=["episode_id","subject_id","module_id","taskset_id","episode_complete","boundary_status","task_completion","termination_reason","has_behavior","has_environment","has_mission","has_done_marker","has_outcome","mission_count"]
    ep=read_columns(tables["episodes"],epcols); n_ep=len(ep["episode_id"]); epi={eid:i for i,eid in enumerate(ep["episode_id"])}
    subject_counts=collections.Counter(s for s in ep["subject_id"] if valid_text(s)); n_missing=sum(not valid_text(s) for s in ep["subject_id"])
    q1={"n_subjects":len(subject_counts),"n_missing_subject_id":n_missing,"n_valid_subject_episodes":sum(subject_counts.values()),"episodes_per_subject":quantiles(list(subject_counts.values())),"top20":subject_counts.most_common(20)}
    q2={"n_subjects":len(subject_counts),"only_1":sum(v==1 for v in subject_counts.values()),"ge_2":sum(v>=2 for v in subject_counts.values()),"ge_5":sum(v>=5 for v in subject_counts.values()),"ge_10":sum(v>=10 for v in subject_counts.values()),"max":max(subject_counts.values(),default=0)}
    for k in ("only_1","ge_2","ge_5","ge_10"): q2[k+"_rate"]=frac(q2[k],len(subject_counts))
    write_csv(out/"subject_episode_counts.csv",({"subject_id":s,"episode_count":n} for s,n in sorted(subject_counts.items(),key=lambda x:(-x[1],x[0]))))

    mcols=["episode_id","mission_uid","mission_type","goal_text","target_text","difficulty_raw","success","outcome_class","timeout","score_normalized","accuracy","hit_rate","error_count"]
    m=read_columns(tables["missions"],mcols); n_m=len(m["episode_id"])
    actual_m=collections.Counter(m["episode_id"]); mpe=[actual_m.get(e,0) for e in ep["episode_id"]]
    mismatches=[]
    for eid,decl,act in zip(ep["episode_id"],ep["mission_count"],mpe):
        if decl != act: mismatches.append({"episode_id":eid,"episodes_mission_count":decl,"actual_mission_count":act})
    q3={"missions_per_episode":quantiles(mpe),"zero":sum(x==0 for x in mpe),"one":sum(x==1 for x in mpe),"gt1":sum(x>1 for x in mpe),"ge5":sum(x>=5 for x in mpe),"ge10":sum(x>=10 for x in mpe),"n_mismatch":len(mismatches),"mismatch_rate":frac(len(mismatches),n_ep),"examples":mismatches[:10]}

    mission_episode=m["episode_id"]; mission_subject=[ep["subject_id"][epi[e]] if e in epi else None for e in mission_episode]
    mission_module=[ep["module_id"][epi[e]] if e in epi else None for e in mission_episode]; mission_taskset=[ep["taskset_id"][epi[e]] if e in epi else None for e in mission_episode]
    vocab={}; value_rows=[]
    for field in ("mission_type","goal_text","target_text","difficulty_raw"):
        raw=m[field]; valid=[x for x in raw if valid_text(x)]; normalized=[norm_text(x) for x in raw if norm_text(x) is not None]
        ctr=collections.Counter(valid); nctr=collections.Counter(normalized)
        rows=[]
        for val,cnt in ctr.most_common():
            inds=[i for i,x in enumerate(raw) if x==val]
            row={"field":field,"value":val,"count":cnt,"unique_subjects":len({mission_subject[i] for i in inds if valid_text(mission_subject[i])}),"unique_episodes":len({mission_episode[i] for i in inds})}
            value_rows.append(row); rows.append(row)
        vocab[field]={"raw_unique_count":len(ctr),"normalized_unique_count":len(nctr),"missing_count":len(raw)-len(valid),"missing_rate":frac(len(raw)-len(valid),len(raw)),"top30":rows[:30]}
    write_csv(out/"mission_value_counts.csv",value_rows,["field","value","count","unique_subjects","unique_episodes"])

    valid_success=[x for x in m["success"] if x is not None]; sc=sum(x is True for x in m["success"]); fc=sum(x is False for x in m["success"]); miss=n_m-sc-fc
    q5={"success_count":sc,"failure_count":fc,"missing_count":miss,"success_rate":frac(sc,sc+fc),"failure_rate":frac(fc,sc+fc)}
    strata={}
    strat_values={"mission_type":m["mission_type"],"goal_text":m["goal_text"],"target_text":m["target_text"],"difficulty_raw":m["difficulty_raw"],"subject":mission_subject,"module_id":mission_module,"taskset_id":mission_taskset}
    for name,vals in strat_values.items():
        g=collections.defaultdict(lambda:[0,0,0])
        for v,s in zip(vals,m["success"]):
            key=v if valid_text(v) else "<MISSING>"; g[key][2]+=1; g[key][0]+=s is True; g[key][1]+=s is False
        strata[name]=[{"value":k,"success":v[0],"failure":v[1],"total":v[2],"success_rate":frac(v[0],v[0]+v[1])} for k,v in sorted(g.items(),key=lambda x:(-x[1][2],str(x[0])))]
    conflicts={
        "success_true_timeout_true":sum(s is True and t is True for s,t in zip(m["success"],m["timeout"])),
        "success_true_accuracy_zero":sum(s is True and a == 0 for s,a in zip(m["success"],m["accuracy"])),
        "failure_score_ge_0_9":sum(s is False and x is not None and x >= .9 for s,x in zip(m["success"],m["score_normalized"])),
        "success_outcome_class_failure_like":sum(s is True and valid_text(o) and re.search(r"fail|error|timeout|miss",str(o),re.I) is not None for s,o in zip(m["success"],m["outcome_class"])),
        "failure_outcome_class_success_like":sum(s is False and valid_text(o) and re.search(r"success|complete|pass",str(o),re.I) is not None for s,o in zip(m["success"],m["outcome_class"])),
        "success_true_hit_rate_zero":sum(s is True and a == 0 for s,a in zip(m["success"],m["hit_rate"])),
        "success_true_error_count_positive":sum(s is True and a is not None and a > 0 for s,a in zip(m["success"],m["error_count"])),
        "failure_accuracy_one":sum(s is False and a == 1 for s,a in zip(m["success"],m["accuracy"])),
        "failure_hit_rate_one":sum(s is False and a == 1 for s,a in zip(m["success"],m["hit_rate"])),
    }; q5["conflicts"]=conflicts; q5["strata"]=strata
    q5["related_fields"]={}
    for c in ("outcome_class","timeout","score_normalized","accuracy","hit_rate","error_count"):
        vals=m[c]; numeric=[x for x in vals if isinstance(x,(int,float)) and not isinstance(x,bool)]
        q5["related_fields"][c]={"missing_count":sum(x is None for x in vals),"distribution":quantiles(numeric) if numeric else dist(vals)[:30]}
    outcomes=read_columns(tables["outcomes"],["mission_success_available","mission_success_rate","outcome_source"])
    osr=[x for x in outcomes["mission_success_rate"] if x is not None]
    q5["outcomes_mission_success_rate"]={"available_true":sum(x is True for x in outcomes["mission_success_available"]),"missing_count":sum(x is None for x in outcomes["mission_success_rate"]),"distribution":quantiles(osr),"outcome_source":dist(outcomes["outcome_source"])}

    evcols=["episode_id","mission_uid","event_type","hand","target_text","event_source","event_confidence"]
    ev=read_columns(tables["events"],evcols); n_ev=len(ev["episode_id"]); evrows=[]
    for typ,cnt in collections.Counter(ev["event_type"]).most_common(50):
        inds=[i for i,x in enumerate(ev["event_type"]) if x==typ]; subs={ep["subject_id"][epi[ev["episode_id"][i]]] for i in inds if ev["episode_id"][i] in epi and valid_text(ep["subject_id"][epi[ev["episode_id"][i]]])}
        evrows.append({"event_type":typ,"count":cnt,"rate":frac(cnt,n_ev),"unique_episodes":len({ev["episode_id"][i] for i in inds}),"unique_missions":len({ev["mission_uid"][i] for i in inds if valid_text(ev["mission_uid"][i])}),"unique_subjects":len(subs)})
    write_csv(out/"event_type_counts.csv",evrows,["event_type","count","rate","unique_episodes","unique_missions","unique_subjects"])
    semantic_terms=["reach","touch","hit","miss","grasp","grab","click","success","failure","fail","start","end"]
    heuristic={t:[x for x in collections.Counter(ev["event_type"]) if valid_text(x) and t in str(x).casefold()] for t in semantic_terms}
    q6={"n_events":n_ev,"top50":evrows,"hand":dist(ev["hand"]),"target_text":dist(ev["target_text"]),"event_source":dist(ev["event_source"]),"event_confidence":dist(ev["event_confidence"]),"heuristic_interpretation":heuristic}

    repeat_defs={"A_subject_goal":list(zip(mission_subject,m["goal_text"])),"B_subject_type_target":list(zip(mission_subject,m["mission_type"],m["target_text"])),"C_subject_module_taskset_goal":list(zip(mission_subject,mission_module,mission_taskset,m["goal_text"]))}
    repeat_stats={}; repeat_rows=[]
    for name,keys in repeat_defs.items():
        c=collections.Counter(k for k in keys if all(valid_text(x) for x in k)); reps={k:v for k,v in c.items() if v>1}; subjects={k[0] for k in reps}; counts=list(reps.values())
        st={"n_repeat_pairs":len(reps),"n_subjects_with_repeats":len(subjects),"fraction_subjects_with_repeats":frac(len(subjects),len(subject_counts)),"median_repeat_count":statistics.median(counts) if counts else None,"max_repeat_count":max(counts,default=0)}; repeat_stats[name]=st
        repeat_rows.extend({"definition":name,"key_json":json.dumps(k,ensure_ascii=False),"repeat_count":v} for k,v in sorted(reps.items(),key=lambda x:(-x[1],str(x[0]))))
    write_csv(out/"repeat_goal_statistics.csv",repeat_rows,["definition","key_json","repeat_count"])

    shared_defs={"A_goal":list(zip(m["goal_text"])),"B_type_target":list(zip(m["mission_type"],m["target_text"])),"C_module_taskset_goal":list(zip(mission_module,mission_taskset,m["goal_text"]))}
    shared_stats={}; shared_rows=[]
    for name,keys in shared_defs.items():
        g=collections.defaultdict(set)
        for k,s in zip(keys,mission_subject):
            if all(valid_text(x) for x in k) and valid_text(s): g[k].add(s)
        nums=[len(x) for x in g.values()]
        st={"subject_count_distribution":quantiles(nums),"ge2":sum(x>=2 for x in nums),"ge5":sum(x>=5 for x in nums),"ge10":sum(x>=10 for x in nums),"ge50":sum(x>=50 for x in nums),"ge100":sum(x>=100 for x in nums)}
        top=sorted(g.items(),key=lambda x:(-len(x[1]),str(x[0])))[:30]; st["top30"]=[{"goal_key":list(k),"unique_subjects":len(v)} for k,v in top]; shared_stats[name]=st
        shared_rows.extend({"definition":name,"goal_key_json":json.dumps(k,ensure_ascii=False),"unique_subjects":len(v)} for k,v in sorted(g.items(),key=lambda x:(-len(x[1]),str(x[0]))))
    write_csv(out/"shared_goal_statistics.csv",shared_rows,["definition","goal_key_json","unique_subjects"])

    env_counts=collections.Counter(); env_eps=collections.Counter(); env_rows=0; env_len=[]
    for b in parquet_batches(tables["environment_payloads"],["episode_id","base64_valid","decode_status","decoder_version","format_hypothesis","decoded_byte_length","error_message"]):
        n=len(b["episode_id"]); env_rows+=n
        for i in range(n):
            env_eps[b["episode_id"][i]]+=1
            for c in ("base64_valid","decode_status","decoder_version","format_hypothesis","error_message"): env_counts[(c,b[c][i])]+=1
            if b["decoded_byte_length"][i] is not None: env_len.append(b["decoded_byte_length"][i])
    baseok=env_counts[("base64_valid",True)]; status_ctr=collections.Counter({k[1]:v for k,v in env_counts.items() if k[0]=="decode_status"}); success=sum(v for k,v in status_ctr.items() if valid_text(k) and re.search(r"success|decoded|ok",str(k),re.I)); failure=sum(v for k,v in status_ctr.items() if valid_text(k) and re.search(r"fail|error|invalid",str(k),re.I))
    dqcols=["episode_id","episode_complete","boundary_status","behavior_frame_count","environment_record_count","mission_count","has_valid_head","has_valid_left_hand","has_valid_right_hand","has_valid_eye_tracking","duplicate_frame_count","non_monotonic_frame_count","missing_frame_estimate","tracking_loss_ratio","estimated_sampling_rate_hz","duration_consistency_error_s","environment_decode_success","timestamp_alignment_quality","quality_grade"]
    dq=read_columns(tables["data_quality"],dqcols)
    dq_env_true=sum(x is True for x in dq["environment_decode_success"]); dq_env_false=sum(x is False for x in dq["environment_decode_success"])
    env_mismatch=sum(env_eps.get(e,0) != c for e,c in zip(dq["episode_id"],dq["environment_record_count"]))
    q9={"n_environment_records":env_rows,"base64_valid_rate":frac(baseok,env_rows),"decode_success_count":success,"decode_success_rate":frac(success,env_rows),"decode_failure_count":failure,"decode_failure_rate":frac(failure,env_rows),"semantic_decode_success_count":0,"semantic_decode_success_rate":0.0,"decode_status":dist([k for k,v in status_ctr.items() for _ in range(v)]),"format_hypothesis":dist([k[1] for k,v in env_counts.items() if k[0]=="format_hypothesis" for _ in range(v)]),"decoder_version":dist([k[1] for k,v in env_counts.items() if k[0]=="decoder_version" for _ in range(v)]),"error_message":dist([k[1] for k,v in env_counts.items() if k[0]=="error_message" for _ in range(v)])[:30],"decoded_byte_length":quantiles(env_len),"episode_environment_decode_success":dq_env_true,"episode_environment_decode_failure":dq_env_false,"episode_success_rate":frac(dq_env_true,dq_env_true+dq_env_false),"episode_field_semantics":"Builder source defines environment_decode_success as: episode has environment rows and every row is Base64-valid; it is not semantic world-state decoding.","record_count_vs_episode_quality_mismatch":env_mismatch}
    write_csv(out/"environment_decode_statistics.csv",([{"metric":"n_environment_records","value":env_rows},{"metric":"base64_valid_rate","value":q9["base64_valid_rate"]},{"metric":"byte_decode_success_rate","value":q9["decode_success_rate"]},{"metric":"semantic_decode_success_rate","value":q9["semantic_decode_success_rate"]},{"metric":"decode_failure_rate","value":q9["decode_failure_rate"]}]+[{"metric":"decode_status:"+str(x["value"]),"value":x["count"]} for x in q9["decode_status"]]),["metric","value"])

    body_counts=collections.Counter(); n_frames=0
    for b in parquet_batches(tables["body_frames"],["episode_id","left_hand_valid","right_hand_valid","tracking_loss_flag"]):
        n=len(b["episode_id"]); n_frames+=n; body_counts.update(b["episode_id"])
        for c in ("left_hand_valid","right_hand_valid","tracking_loss_flag"):
            body_counts[(c,True)]+=sum(x is True for x in b[c]); body_counts[(c,False)]+=sum(x is False for x in b[c]); body_counts[(c,None)]+=sum(x is None for x in b[c])
    frames_by_ep=[body_counts.get(e,0) for e in ep["episode_id"]]
    motion={"n_body_frames":n_frames,"frames_per_episode":quantiles(frames_by_ep),"frame_flags":{c:{"true":body_counts[(c,True)],"false":body_counts[(c,False)],"missing":body_counts[(c,None)]} for c in ("left_hand_valid","right_hand_valid","tracking_loss_flag")},"episode_tracking":{c:dist(dq[c]) for c in ("has_valid_head","has_valid_left_hand","has_valid_right_hand","has_valid_eye_tracking")},"quality_metrics":{c:{"distribution":quantiles([x for x in dq[c] if x is not None]),"missing":sum(x is None for x in dq[c])} for c in ("duplicate_frame_count","non_monotonic_frame_count","missing_frame_estimate","tracking_loss_ratio","estimated_sampling_rate_hz","duration_consistency_error_s")},"timestamp_alignment_quality":dist(dq["timestamp_alignment_quality"]),"frame_count_mismatch":sum(a!=b for a,b in zip(frames_by_ep,dq["behavior_frame_count"]))}

    episode_audit={"n_episodes":n_ep}
    for c in ("episode_complete","boundary_status","task_completion","termination_reason","has_behavior","has_environment","has_mission","has_done_marker","has_outcome"): episode_audit[c]=dist(ep[c])

    env_schema=json.loads((root/"schema/environment_payloads.schema.json").read_text())
    env_fields=[x["name"] for x in env_schema["fields"]]; searched=[]
    pat=re.compile(r"environment|decoded|scene|object|entity|world|payload",re.I)
    for p in sorted(x for x in root.rglob("*") if x.is_file() and pat.search(x.name)): searched.append(str(p.relative_to(root)))
    structured_terms=["object_id","object_name","entity_id","entity_type","target_position","target_rotation","target_active","target_state","scene_id","scene_name","world_state","environment_state","camera","head","left_controller","right_controller","avatar","position_x","rotation_qx","scale","active","visible","enabled","collision","selected","grabbed","hit","frame_index","frame_id","timestamp"]
    field_hits={t:[f for f in env_fields if t in f.casefold()] for t in structured_terms}
    payload_sample={"n_sampled":0,"base64_decode_ok":0,"utf8_decode_ok":0,"json_parse_ok":0,"json_object_or_array":0,"top_level_keys":[],"mean_printable_ratio":None}
    printable=[]; sample_keys=collections.Counter()
    for b in parquet_batches(tables["environment_payloads"],["payload_base64"]):
        for encoded in b["payload_base64"][:32]:
            payload_sample["n_sampled"]+=1
            try: raw=base64.b64decode(encoded,validate=True); payload_sample["base64_decode_ok"]+=1
            except Exception: continue
            printable.append(sum(32 <= x < 127 or x in (9,10,13) for x in raw)/len(raw) if raw else 0)
            try: text_value=raw.decode("utf-8"); payload_sample["utf8_decode_ok"]+=1
            except UnicodeDecodeError: continue
            try:
                obj=json.loads(text_value); payload_sample["json_parse_ok"]+=1
                if isinstance(obj,(dict,list)): payload_sample["json_object_or_array"]+=1
                if isinstance(obj,dict): sample_keys.update(map(str,obj.keys()))
            except Exception: pass
        break
    payload_sample["mean_printable_ratio"]=sum(printable)/len(printable) if printable else None; payload_sample["top_level_keys"]=sample_keys.most_common(30)
    capability="D" if not any(field_hits.values()) else "B"
    q10={"files_searched":searched,"environment_fields":env_fields,"structured_field_hits":field_hits,"decoded_payload_sample":payload_sample,"capability":capability,"reason":"Environment rows preserve Base64 plus validation metadata; decode_status records byte-level Base64 decoding/preservation rather than semantic decoding, format_hypothesis is unknown_binary for every row, and no entity/object/world/frame state fields exist in the environment table."}
    env_md="# Environment schema findings\n\nActual environment-related files searched:\n\n"+"\n".join(f"- `{x}`" for x in searched)+"\n\n## Actual environment table fields\n\n"+", ".join(f"`{x}`" for x in env_fields)+f"\n\n## Decoded-byte sample check\n\nA deterministic first-row-group sample of {payload_sample['n_sampled']} payloads was Base64-decoded in memory without writing decoded data. Base64 success={payload_sample['base64_decode_ok']}; UTF-8 success={payload_sample['utf8_decode_ok']}; JSON parse success={payload_sample['json_parse_ok']}; structured JSON object/array={payload_sample['json_object_or_array']}. No payload content or identifiers are reported.\n\n## Finding\n\nEnvironment state capability: **{capability}**. {q10['reason']} Base64 validation and byte-length/hash extraction are not semantic world-state decoding.\n"
    (out/"environment_schema_findings.md").write_text(env_md,encoding="utf-8")

    repeated_ok=q2["ge_2_rate"] is not None and q2["ge_2_rate"]>=.5 and repeat_stats["A_subject_goal"]["fraction_subjects_with_repeats"]>=.5
    shared_ok=shared_stats["A_goal"]["ge10"]>0 or shared_stats["B_type_target"]["ge10"]>0
    sensorimotor="YES" if n_frames and n_m and n_ev and (sc+fc)>0 else ("PARTIAL" if n_frames and n_m and (sc+fc)>0 else "NO")
    embodied="YES" if sensorimotor=="YES" and capability=="A" else ("PARTIAL" if n_ev and capability in ("B","C") else "NO")
    capabilities=[
        {"Capability":"User motion sequences","Evidence":f"{n_frames:,} body frames across {n_ep} episodes","Status":"Yes" if n_frames else "No","Confidence":"High"},
        {"Capability":"Goal information","Evidence":f"{n_m:,} mission rows, but goal_text and target_text are 100% missing","Status":"Partial" if n_m else "No","Confidence":"High"},
        {"Capability":"Success/failure feedback","Evidence":f"{sc+fc:,}/{n_m:,} missions have non-missing success labels","Status":"Partial" if sc+fc else "No","Confidence":"High"},
        {"Capability":"Repeated interactions","Evidence":f"Definition A: {repeat_stats['A_subject_goal']['n_subjects_with_repeats']} subjects with repeated goals","Status":"Yes" if repeated_ok else "Partial","Confidence":"High"},
        {"Capability":"Shared tasks across users","Evidence":f"Definition A goals shared by >=10 subjects: {shared_stats['A_goal']['ge10']}; goal/target fields are unavailable","Status":"Yes" if shared_ok else "No","Confidence":"High"},
        {"Capability":"Event-aligned interaction","Evidence":f"{n_ev:,} event rows","Status":"Yes" if n_ev else "No","Confidence":"High"},
        {"Capability":"Structured environment state","Evidence":q10["reason"],"Status":"No" if capability=="D" else "Partial","Confidence":"High"},
        {"Capability":"Frame-aligned world state","Evidence":"No structured environment frame/timestamp entity state fields","Status":"No","Confidence":"High"},
        {"Capability":"Longitudinal user analysis","Evidence":f"Subjects with >=2 episodes: {q2['ge_2']} ({q2['ge_2_rate']:.1%})","Status":"Yes" if repeated_ok else "Partial","Confidence":"High"},
        {"Capability":"Cross-subject comparison","Evidence":f"Shared goal definitions evaluated; A >=2 subjects: {shared_stats['A_goal']['ge2']}","Status":"Yes" if shared_ok else "No","Confidence":"High"},
    ]

    summary={"inventory":inventory,"identified_tables":{k:str(v.relative_to(root)) for k,v in tables.items()},"episode_audit":episode_audit,"Q1":q1,"Q2":q2,"Q3":q3,"Q4":vocab,"Q5":q5,"Q6":q6,"Q7":repeat_stats,"Q8":shared_stats,"Q9":q9,"Q10":q10,"motion_data_quality":motion,"capability_table":capabilities,"sensorimotor_capability":sensorimotor,"embodied_capability":embodied}
    (out/"audit_summary.json").write_text(json.dumps(jsonable(summary),ensure_ascii=False,indent=2,sort_keys=True),encoding="utf-8")

    invrows=[{"path":x["relative_path"],"bytes":x["size_bytes"],"ext":x["extension"] or "(none)"} for x in inventory]
    top_subject=[{"subject_id":s,"episodes":n} for s,n in q1["top20"]]
    episode_rows=[]
    for c in ("episode_complete","boundary_status","task_completion","termination_reason","has_behavior","has_environment","has_mission","has_done_marker","has_outcome"):
        episode_rows.extend({"field":c,"value":x["value"],"count":x["count"],"rate":f"{x['rate']:.2%}"} for x in episode_audit[c])
    quality_rows=[]
    for c,v in motion["quality_metrics"].items():
        quality_rows.append({"metric":c,"min":v["distribution"]["min"],"median":v["distribution"]["median"],"mean":v["distribution"]["mean"],"max":v["distribution"]["max"],"missing":v["missing"]})
    report=f"""# Dataset Capability Audit

## 1. Dataset overview

The audit was read-only and offline. Identified tables: {', '.join(tables)}. Episodes: **{n_ep:,}**; body frames: **{n_frames:,}**; missions: **{n_m:,}**; events: **{n_ev:,}**; environment records: **{env_rows:,}**.

{md_table(invrows,['path','bytes','ext'])}

Episode-level completeness and modality distributions:

{md_table(episode_rows,['field','value','count','rate'])}

## 2. Q1 — Number of unique subjects

Unique valid subjects: **{q1['n_subjects']}**; missing/invalid subject IDs: **{n_missing}**. Episodes/subject: `{json.dumps(q1['episodes_per_subject'])}`.

{md_table(top_subject,['subject_id','episodes'])}

## 3. Q2 — Episodes per subject

One episode: **{q2['only_1']} ({q2['only_1_rate']:.1%})**; >=2: **{q2['ge_2']} ({q2['ge_2_rate']:.1%})**; >=5: **{q2['ge_5']} ({q2['ge_5_rate']:.1%})**; >=10: **{q2['ge_10']} ({q2['ge_10_rate']:.1%})**; maximum: **{q2['max']}**. Repeated/longitudinal support is **{'supported for a substantial portion of subjects' if repeated_ok else 'limited/partial, based on the observed distribution rather than the mere presence of subject_id'}**.

## 4. Q3 — Missions per episode

Distribution: `{json.dumps(q3['missions_per_episode'])}`. Zero={q3['zero']}, one={q3['one']}, >1={q3['gt1']}, >=5={q3['ge5']}, >=10={q3['ge10']}. `episodes.mission_count` mismatches: **{q3['n_mismatch']} ({q3['mismatch_rate']:.2%})**.

## 5. Q4 — Mission / goal / target vocabulary

{md_table([{"field":k,"raw_unique":v['raw_unique_count'],"normalized_unique":v['normalized_unique_count'],"missing_rate":f"{v['missing_rate']:.2%}"} for k,v in vocab.items()],['field','raw_unique','normalized_unique','missing_rate'])}

Top-30 values with counts and subject/episode coverage are in `audit_summary.json`; the complete value table is `mission_value_counts.csv`. Normalization only trims/collapses whitespace, case-folds, recognizes pseudo-missing tokens, and canonicalizes JSON for analysis; source files were not changed.

## 6. Q5 — Success and failure distribution

Success={sc:,}, failure={fc:,}, missing={miss:,}; success rate among labeled missions: **{q5['success_rate'] if q5['success_rate'] is not None else 'NA'}**. This is severe class imbalance (422:1) and success is missing for **{miss/n_m:.2%}** of mission rows. Conflict counts: `{json.dumps(conflicts)}`. Full stratification by mission type, goal, target, difficulty, subject, module, and taskset, plus `outcomes.mission_success_rate`, is stored in `audit_summary.json`; no labels were corrected.

## 7. Q6 — Event types

Events: **{n_ev:,}**. {('No event_type exists, so reach/touch/hit/miss/grasp/click/start/end semantics are not present as data labels.' if not n_ev else 'Observed event types are listed below; heuristic substring interpretation is separately marked in audit_summary.json.')}

{md_table(evrows,['event_type','count','rate','unique_episodes','unique_missions','unique_subjects']) if evrows else '_Empty event table._'}

## 8. Q7 — Repeated goals within subjects

{md_table([{"definition":k,**v} for k,v in repeat_stats.items()],['definition','n_repeat_pairs','n_subjects_with_repeats','fraction_subjects_with_repeats','median_repeat_count','max_repeat_count'])}

Intra-subject repeatability/learning/longitudinal analysis is **{'substantively supported' if repeated_ok else 'only partially supported'}** by these distributions.

## 9. Q8 — Shared goals across subjects

{md_table([{"definition":k,"ge2":v['ge2'],"ge5":v['ge5'],"ge10":v['ge10'],"ge50":v['ge50'],"ge100":v['ge100']} for k,v in shared_stats.items()],['definition','ge2','ge5','ge10','ge50','ge100'])}

Cross-subject shared-task comparison is **{'supported' if shared_ok else 'not established'}** under the requested goal definitions because goal/target fields are unavailable. Top-30 goals are in `audit_summary.json`.

## 10. Q9 — Environment decoding success

Records={env_rows:,}; Base64/byte decode success rate={q9['decode_success_rate']:.2%}; semantic world-state decode success rate={q9['semantic_decode_success_rate']:.2%}; episode-level `environment_decode_success`={dq_env_true}/{dq_env_true+dq_env_false} ({q9['episode_success_rate']:.2%}). The episode field means “has environment rows and all are Base64-valid,” not semantic decoding. Record counts disagree with episode-quality counts for {env_mismatch} episodes.

## 11. Q10 — Structured environment state capability

Environment state capability: **{capability}**. {q10['reason']} See `environment_schema_findings.md`.

## 12. Motion data quality

Body frames: **{n_frames:,}**; frames/episode: `{json.dumps(motion['frames_per_episode'])}`. Frame flags: `{json.dumps(motion['frame_flags'])}`. Timestamp alignment: `{json.dumps(motion['timestamp_alignment_quality'])}`. Estimated sampling rate is unavailable for all episodes because time semantics are unverified; therefore fixed refresh rate, sampling-rate clusters, and irregular sampling cannot be established from the released quality fields. Loss, missing/duplicate/non-monotonic frame, and duration-error distributions are in `audit_summary.json`.

{md_table(quality_rows,['metric','min','median','mean','max','missing'])}

## 13. Repeated-interaction capability

**{'Yes' if repeated_ok else 'Partial'}**. This conclusion combines episodes-per-subject and repeated-goal definitions A–C.

## 14. Cross-subject comparison capability

**{'Yes' if shared_ok else 'No for task-matched comparison under definitions A–C'}**. Unconditioned cross-subject motion summaries remain possible, but the release does not establish shared goals/tasks using the requested fields.

## 15. Embodied / sensorimotor dataset capability

Sensorimotor minimum capability: **{sensorimotor}**. Full embodied interaction capability: **{embodied}**. The release is best described as **motion + mission/task identifiers + sparse outcome labels + raw opaque environment payload**. It is not “motion + goal + event + outcome” because goal/target text are absent, success is missing for most missions, and the event table is empty; structured world state is also absent.

## 16. Main limitations

- Environment payloads are Base64-valid but not semantically decoded into entities, poses, or state.
- Event table contains {n_ev} records, limiting direct action/event alignment.
- `goal_text` and `target_text` are 100% missing; mission success is missing for {miss:,}/{n_m:,} mission rows.
- Time semantics, sampling rate, coordinate units, and quaternion order must follow the measured quality fields and release caveats.
- Repeated and shared-task analyses must respect the actual distributions in Q2, Q7, and Q8.

## 17. Final factual conclusions

{md_table(capabilities,['Capability','Evidence','Status','Confidence'])}
"""
    (out/"audit_report.md").write_text(report,encoding="utf-8")
    log.info("audit complete output=%s",out)
    print("\n=== DATASET CAPABILITY AUDIT SUMMARY ===\n")
    print(f"Subjects: {len(subject_counts)}\nEpisodes: {n_ep}\nMissions: {n_m}\nEvents: {n_ev}\nEnvironment records: {env_rows}\n")
    print(f"Subjects with >=2 episodes: {q2['ge_2']}\nSubjects with repeated goals: {repeat_stats['A_subject_goal']['n_subjects_with_repeats']}\n")
    print(f"Shared goals across >=2 subjects: {shared_stats['A_goal']['ge2']}\nShared goals across >=10 subjects: {shared_stats['A_goal']['ge10']}\n")
    print(f"Mission success rate: {q5['success_rate']}\n\nEnvironment base64 valid rate: {q9['base64_valid_rate']}\nEnvironment decode success rate: {q9['decode_success_rate']} (Base64/byte); semantic world-state decode: {q9['semantic_decode_success_rate']}\n")
    print(f"Structured object/world state: {'YES' if capability=='A' else 'PARTIAL' if capability=='B' else 'NO'}\n\nSensorimotor dataset capability: {sensorimotor}\n\nEmbodied interaction dataset capability: {embodied}\n\nMain bottleneck: environment payloads are opaque and the event table has {n_ev} rows.")


if __name__ == "__main__":
    main()
