"""素材库索引：兼容 JSON、分页、来源与备注、原子持久化。"""
from __future__ import annotations
import copy
import hashlib
import json
import logging
import math
import subprocess
import threading
import time
from pathlib import Path
from ..config import app_data_dir
from ..download.ffmpeg_tools import ffmpeg_exe
from ..utils import safe_filename
logger = logging.getLogger(__name__)
CREATE_NO_WINDOW = getattr(subprocess,"CREATE_NO_WINDOW",0)
THUMB_EDGE = 160
VIDEO_SUFFIXES = {".mp4",".mkv",".webm",".mov",".flv",".ts",".m4v"}

def _entry_id(path):
    return hashlib.md5(str(Path(path).absolute()).lower().encode("utf-8")).hexdigest()[:16]

class LibraryStore:
    def __init__(self,path=None,thumbs_dir=None):
        base=app_data_dir()
        self.path=path or base/"library.json"
        self.thumbs_dir=thumbs_dir or base/"thumbs"
        self._lock=threading.RLock()
        self.load_error=""
        self._items=self._load()

    def _load(self):
        try:
            rows=json.loads(self.path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return []
        except Exception:
            logger.exception("读取素材库失败")
            self.load_error="素材库索引读取失败，已保护原文件并停止写入；请备份、修复索引后重启。"
            return []
        if not isinstance(rows,list):
            self.load_error="素材库索引格式不正确，已保护原文件并停止写入；请备份、修复索引后重启。"
            return []
        result={}
        for row in rows:
            if not isinstance(row,dict) or not isinstance(row.get("path"),str) or not row["path"].strip() or "\x00" in row["path"]:
                continue
            row=dict(row)
            try:
                row["id"]=_entry_id(Path(row["path"]))
                for key in ("name","kind","source","page_url","thumb","notes"):
                    row[key]=row.get(key) if isinstance(row.get(key),str) else ""
                row["notes"]=row["notes"][:20000]
                row["name"]=row["name"] or Path(row["path"]).name
                row["tags"]=[str(t)[:120] for t in row.get("tags",[]) if isinstance(t,str)][:64] if isinstance(row.get("tags"),list) else []
                for key in ("size","created","mtime","duration"):
                    n=float(row.get(key) or 0)
                    row[key]=max(0,n) if math.isfinite(n) else 0
                row["created"]=min(row["created"],time.time()+86400)
                row["size"]=int(row["size"])
                result.setdefault(row["id"],row)
            except (ValueError,TypeError,OverflowError):
                continue
        return list(result.values())

    def _persist(self,items):
        if self.load_error:
            raise RuntimeError(self.load_error)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        temp=self.path.with_name(self.path.name+".tmp")
        try:
            temp.write_text(json.dumps(items,ensure_ascii=False,indent=1),encoding="utf-8")
            temp.replace(self.path)
        finally:
            temp.unlink(missing_ok=True)
        self._items=items

    def items(self):
        with self._lock:
            return copy.deepcopy(self._items)

    def get(self,entry_id):
        with self._lock:
            return copy.deepcopy(next((x for x in self._items if x["id"]==entry_id),None))

    def get_many(self,entry_ids):
        entry_ids=list(entry_ids)
        keys=set(entry_ids)
        with self._lock:
            by_id={e["id"]:e for e in self._items if e["id"] in keys}
            return [copy.deepcopy(by_id[key]) for key in entry_ids if key in by_id]

    def search(self,query="",kind=""):
        keyword=query.strip().lower()
        with self._lock:
            result=[]
            for item in self._items:
                if kind and item.get("kind")!=kind:
                    continue
                text=" ".join(str(item.get(k,"")) for k in ("name","source","page_url","path","notes"))+" "+" ".join(item.get("tags",[]))
                if not keyword or keyword in text.lower():
                    result.append(copy.deepcopy(item))
            return result

    def page(self,query="",kind="",page=0,page_size=60,sort="recent"):
        keyword=query.strip().lower()
        with self._lock:
            items=[e for e in self._items if (not kind or e.get("kind")==kind)
                   and (not keyword or keyword in (" ".join(str(e.get(k,"")) for k in
                        ("name","source","page_url","path","notes"))+" "+" ".join(e.get("tags",[]))).lower())]
            total=len(self._items)
        sorts={"recent":lambda e:e.get("created",0),"oldest":lambda e:e.get("created",0),
               "name":lambda e:e.get("name","").lower(),"size":lambda e:e.get("size",0)}
        items.sort(key=sorts.get(sort,sorts["recent"]),reverse=sort in ("recent","size"))
        size=max(1,min(240,int(page_size)))
        pages=max(1,(len(items)+size-1)//size)
        page=max(0,min(int(page),pages-1))
        return {"items":copy.deepcopy(items[page*size:(page+1)*size]),"page":page,"pages":pages,"matched":len(items),"total":total}

    def find_by_source(self,url):
        with self._lock:
            return copy.deepcopy([e for e in self._items if url and e.get("source")==url])

    def add(self,path,kind="file",title="",source="",tags=None,page_url=""):
        return self.add_many([dict(path=path,kind=kind,title=title,source=source,tags=tags,page_url=page_url)])[0]

    def add_many(self,records):
        prepared=[(Path(r["path"]).absolute(),r) for r in records]
        prepared=[(path,path.stat(),r) for path,r in prepared]
        if not prepared:
            return []
        with self._lock:
            old_by_id={e["id"]:e for e in self._items}
            new_by_id={}
            results=[]
            for path,stat,r in prepared:
                key=_entry_id(path);old=new_by_id.get(key,old_by_id.get(key,{}))
                same=old.get("size")==stat.st_size and old.get("mtime")==stat.st_mtime
                entry={**old,"id":key,"path":str(path),"name":r.get("title") or path.name,
                       "kind":r.get("kind","file"),"size":stat.st_size if path.is_file() else 0,
                       "created":old.get("created") or time.time(),"mtime":stat.st_mtime,
                       "source":r.get("source") or old.get("source",""),"page_url":r.get("page_url") or old.get("page_url",""),
                       "notes":old.get("notes",""),"tags":list(dict.fromkeys(old.get("tags",[])+list(r.get("tags") or []))),
                       "folder":path.is_dir(),"missing":False,"thumb":old.get("thumb","") if same else "",
                       "duration":old.get("duration",0) if same else 0}
                new_by_id[key]=entry;results.append(copy.deepcopy(entry))
            self._persist(list(reversed(list(new_by_id.values())))+[e for e in self._items if e["id"] not in new_by_id])
            return results

    def remove(self,entry_id):
        self.remove_many([entry_id])

    def remove_many(self,entry_ids):
        keys=set(entry_ids)
        with self._lock:
            self._persist([e for e in self._items if e["id"] not in keys])

    def update_details(self,entry_id,tags,notes):
        with self._lock:
            items=copy.deepcopy(self._items)
            entry=next((e for e in items if e["id"]==entry_id),None)
            if entry is None:
                raise ValueError("素材记录已不存在")
            entry["tags"]=list(dict.fromkeys(t.strip()[:120] for t in tags if t.strip()))[:64]
            entry["notes"]=notes[:20000]
            self._persist(items)
            return copy.deepcopy(entry)

    def relocate(self,entry_id,target):
        target=Path(target).absolute()
        if not target.is_file():
            raise ValueError("请选择现有的素材文件")
        with self._lock:
            entry=self.get(entry_id)
            if not entry:
                raise ValueError("素材记录已不存在")
            if target.suffix.lower()!=Path(entry["path"]).suffix.lower():
                raise ValueError("重新定位请选择相同扩展名的文件")
            key=_entry_id(target)
            if key!=entry_id and any(e["id"]==key for e in self._items):
                raise ValueError("该文件已在素材库中，未合并或覆盖记录")
            stat=target.stat()
            entry["metadata"]=self.metadata(entry_id)
            entry.update(id=key,path=str(target),name=target.name,size=stat.st_size,mtime=stat.st_mtime,thumb="",duration=0,missing=False)
            self._persist([entry if e["id"]==entry_id else e for e in self._items])
            return copy.deepcopy(entry)

    def rename_file(self,entry_id,new_stem):
        with self._lock:
            entry=self.get(entry_id)
            if not entry:
                return None
            path=Path(entry["path"])
            if not path.is_file():
                raise ValueError("只能重命名现有文件")
            name=safe_filename(new_stem,120)
            if name!=new_stem.strip() or not new_stem.strip():
                raise ValueError("文件名称包含无效字符或为空")
            target=path.with_name(name+path.suffix)
            if target==path:
                return entry
            if target.exists():
                raise FileExistsError(f"同名文件已存在：{target.name}")
            path.rename(target)
            try:
                return self.relocate(entry_id,target)
            except Exception:
                if not path.exists():
                    target.rename(path)
                raise

    def refresh_files(self,entry_ids):
        observed={}
        for e in self.get_many(entry_ids):
            try:
                path=Path(e["path"]);stat=path.stat()
                observed[e["id"]]=(e["path"],False,0 if path.is_dir() else stat.st_size,stat.st_mtime)
            except OSError:
                observed[e["id"]]=(e["path"],True,None,None)
        with self._lock:
            items=copy.deepcopy(self._items)
            for e in items:
                value=observed.get(e["id"])
                if not value or e["path"]!=value[0]:
                    continue
                _,missing,size,mtime=value
                if not missing and (size!=e.get("size") or mtime!=e.get("mtime")):
                    e.update(size=size,mtime=mtime,thumb="",duration=0)
                e["missing"]=missing
            self._persist(items)

    def metadata(self,entry_id):
        entry=self.get(entry_id)
        if not entry:
            return {}
        path=Path(entry["path"])
        result=copy.deepcopy(entry.get("metadata",{})) if isinstance(entry.get("metadata"),dict) else {}
        for label,candidate in (("处理记录",path.with_suffix(path.suffix+".处理信息.json")),("页面信息",path.parent/"来源信息.json")):
            try:
                if candidate.is_file() and candidate.stat().st_size<=1024*1024:
                    result[label]=json.loads(candidate.read_text(encoding="utf-8-sig"))
            except (OSError,ValueError,RecursionError):
                continue
        return result

    def ensure_thumb(self,entry):
        path=Path(entry["path"])
        if not path.is_file():
            return ""
        stat=path.stat()
        fingerprint=hashlib.md5(f"{stat.st_size}:{stat.st_mtime_ns}".encode()).hexdigest()[:10]
        thumb=self.thumbs_dir/f"{entry['id']}_{fingerprint}.jpg"
        if not thumb.exists():
            self.thumbs_dir.mkdir(parents=True,exist_ok=True)
            try:
                ok=self._video_thumb(path,thumb) if path.suffix.lower() in VIDEO_SUFFIXES else self._image_thumb(path,thumb)
            except Exception:
                logger.exception("生成缩略图失败")
                return ""
            if not ok:
                return ""
        with self._lock:
            items=copy.deepcopy(self._items)
            for e in items:
                if e["id"]==entry["id"]:
                    e.update(thumb=str(thumb),size=stat.st_size,mtime=stat.st_mtime)
            self._persist(items)
        return str(thumb)

    @staticmethod
    def _image_thumb(source: Path, dest: Path) -> bool:
        try:
            from PIL import Image, ImageOps
        except ImportError:
            return False
        try:
            with Image.open(source) as image:
                if image.width*image.height>30_000_000:
                    return False
                image=ImageOps.exif_transpose(image)
                image.thumbnail((THUMB_EDGE, THUMB_EDGE))
                image.convert("RGB").save(dest, "JPEG", quality=82)
            return True
        except Exception:
            return False

    @staticmethod
    def _video_thumb(source: Path, dest: Path) -> bool:
        command = [
            ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
            "-ss", "0.5", "-i", str(source), "-frames:v", "1",
            "-vf", f"scale='min({THUMB_EDGE},iw)':-2", "-q:v", "4", str(dest),
        ]
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=CREATE_NO_WINDOW,
            timeout=30,
        )
        return result.returncode == 0 and dest.exists() and dest.stat().st_size > 0
