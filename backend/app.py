from .seo import basename, video_filename
import asyncio
import json
import shutil
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse, Response
import math
import subprocess
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict
from PIL import Image, ImageOps
from . import store, worker
from .config import ROOT, settings
from .media import probe
from .providers import connection_checks, search_photos, download_photo, PROVIDER_RETRY_VERSION
from .timeline import validate_plan, keep_spans,assembly_spans
from .matting_schema import BackgroundRemoval, validate_duration
from .timeline import PhotoCrop, VideoFrame

class Options(BaseModel):
    model_config=ConfigDict(extra='ignore',allow_inf_nan=False)
    ratio: Literal['9:16','16:9','original']='9:16'
    style: Literal['auto','energetic','education']='auto'
    density: float=Field(default=1,ge=.3,le=1.7)
    subtitles: Literal['bilingual','vi','off']='bilingual'
    language: Literal['vi','en','auto']='auto'
    sfx: bool=True
    auto_volume: bool=True
    zoom: bool=True
    fit: Literal['contain','cover']='contain'
    focus_x: float=Field(default=.5,ge=0,le=1)
    layout_mode: Literal['legacy','lesson']='legacy'
    speaker_x: float | None=Field(default=None,ge=0,le=1)
    speaker_y: float | None=Field(default=None,ge=0,le=1)
    speaker_scale: float=Field(default=1,ge=.65,le=1.5)
    landscape_layout: Literal['classic','circle']='classic'
    portrait_layout: Literal['classic','circle']='classic'
    cut_strength: Literal['none','light','medium','strong']='strong'
    speaker_size: float=Field(default=.25,ge=.15,le=.4)
    animate_media: bool=False
    photo_interval: float=Field(default=5.0,ge=3.0,le=12.0)
    video_frames: dict[Literal['9:16','16:9'],VideoFrame]=Field(default_factory=dict)
    background_removal: BackgroundRemoval=Field(default_factory=BackgroundRemoval)

class SampleBody(BaseModel):
    filename: str
    title: str='Bài học mới'
    options: Options=Field(default_factory=Options)

class SavePlan(BaseModel):
    revision: int
    plan: dict
    options: Options
    render_preview: bool=True

class DraftChunk(BaseModel):
    vi: str=Field(default='',max_length=100)
    en: str=Field(default='',max_length=140)

class DraftLesson(BaseModel):
    vi: str=Field(default='',max_length=800)
    en: str=Field(default='',max_length=1000)
    chunks: list[DraftChunk]=Field(default_factory=list,max_length=3)
    asset_id: str | None=None
    photo_candidates: list[str]=Field(default_factory=list,max_length=10)
    photo_playlist: list[str] | None=Field(default=None,max_length=20)
    photo_crops: dict[Literal['9:16','16:9'],PhotoCrop]=Field(default_factory=dict)

class DraftCaption(BaseModel):
    vi: str=Field(default='',max_length=1000)
    en: str=Field(default='',max_length=1500)

class PreviewScene(BaseModel):
    sequence: int=Field(default=0,ge=0)
    lesson: DraftLesson
    caption: DraftCaption | None=None
    options: Options

class RevisionBody(BaseModel):
    prompt: str=Field(min_length=3,max_length=2000)

class PhotoBody(BaseModel):
    query: str=Field(min_length=1,max_length=200)
    photo_id: str=Field(pattern=r'^\d+$')

class RestoreBody(BaseModel):
    revision: int=Field(ge=1)
    render_preview: bool=True

class PhotoPoolBody(BaseModel):
    revision: int=Field(ge=1)
    refresh: bool=False

@asynccontextmanager
async def lifespan(app):
    store.init()
    store.repair_project_titles()
    from . import retention
    await asyncio.to_thread(retention.sweep)
    worker.start()
    from . import automation
    folder_stop=automation.start()
    async def maintain():
        while True:
            await asyncio.sleep(3600)
            await asyncio.to_thread(retention.sweep)
    maintenance=asyncio.create_task(maintain())
    try:yield
    finally:
        folder_stop.set()
        maintenance.cancel()
        try:await maintenance
        except asyncio.CancelledError:pass

app=FastAPI(title='VietCut Studio',version='1.5.3',lifespan=lifespan)

class AutomationConfig(BaseModel):
    folder: str | None=None
    enabled: bool | None=None
    remove_background: bool | None=None
    auto_delete_days: int | None=Field(default=None,ge=0,le=365)
    youtube_publish_hour: str | None=None
    youtube_headless: bool | None=None

class ApprovePublishBody(BaseModel):
    start_date: str | None=None

class MarkScheduledBody(BaseModel):
    scheduled_date: str | None=None
    publish_hour: str | None=None

class ProjectTitle(BaseModel):
    title: str=Field(min_length=1,max_length=120)

@app.get('/api/automation')
def automation_read():
    from .automation import snapshot
    return snapshot()

@app.put('/api/automation')
def automation_config(body:AutomationConfig):
    from .automation import configure,snapshot
    configure(body.folder,body.enabled,remove_background=body.remove_background,auto_delete_days=body.auto_delete_days,youtube_publish_hour=body.youtube_publish_hour,youtube_headless=body.youtube_headless)
    return snapshot()

@app.get('/api/youtube/uploads')
def youtube_uploads():
    from .youtube import list_uploads
    return {'uploads':list_uploads()}

@app.post('/api/youtube/login')
def youtube_login():
    from .youtube import open_login_session
    return open_login_session()

@app.post('/api/projects/{project_id}/approve-publish')
def approve_publish(project_id:str,body:ApprovePublishBody | None=None):
    from . import automation, youtube
    project=store.read(project_id)
    if not project.get('plan'):
        raise ValueError('Dự án chưa có phương án dựng.')
    folder=store.folder(project_id)
    source_hash=automation.digest(folder/project['source_file'])
    exp=project.get('export')
    export_hash=automation.digest(folder/exp['file']) if exp and (folder/exp['file']).is_file() else ''
    video_title,_=youtube.build_youtube_metadata(project)
    youtube.check_duplicate(source_hash,export_hash,title=video_title)
    req={'start_date':body.start_date} if body and body.start_date else {}
    return store.job_create(project_id,'approve_publish',req)

@app.post('/api/projects/{project_id}/youtube/mark-scheduled')
def youtube_mark_scheduled(project_id:str,body:MarkScheduledBody | None=None):
    from datetime import date as _date
    from . import automation, youtube
    with store.LOCK:
        project=store.read(project_id)
        folder=store.folder(project_id)
        source_hash=automation.digest(folder/project['source_file'])
        exp=project.get('export')
        export_hash=automation.digest(folder/exp['file']) if exp and (folder/exp['file']).is_file() else ''
        video_title,_=youtube.build_youtube_metadata(project)
        scheduled_date=(body.scheduled_date if body and body.scheduled_date else None) or youtube.next_available_slot()
        _date.fromisoformat(scheduled_date)
        publish_hour=(body.publish_hour if body and body.publish_hour else None) or automation.config().get('youtube_publish_hour','19:00')
        youtube.check_duplicate(source_hash,export_hash,title=video_title)
        record=youtube.record_upload(project['id'],source_hash,export_hash,scheduled_date,publish_hour,video_title,'scheduled','')
        store.update(project['id'],youtube=record)
        with store.connect() as conn:
            conn.execute("UPDATE jobs SET status='succeeded', progress=100, message='Đã ghi nhận lịch đăng YouTube', error=NULL, updated=? WHERE project_id=? AND kind='approve_publish' AND status='failed'",(store.now(),project_id))
    return project_read(project_id)

@app.delete('/api/projects/{project_id}/youtube')
def youtube_clear_status(project_id:str):
    from . import youtube
    with store.LOCK:
        idle(project_id)
        youtube.clear_project_upload(project_id)
    return project_read(project_id)

@app.post('/api/automation/folder')
def automation_folder():
    from .automation import native_folder
    return {'folder':native_folder()}

@app.post('/api/automation/scan')
def automation_scan():
    from .automation import scan,snapshot
    scan(force=True)
    return snapshot()

@app.post('/api/automation/items/{code}/retry')
def automation_retry(code:str):
    from .automation import retry
    return retry(code)

@app.post('/api/automation/retry-all')
def automation_retry_all():
    from .automation import retry_all,snapshot
    result=retry_all()
    return {**result,**snapshot()}

@app.patch('/api/projects/{project_id}/title')
def project_title(project_id:str,body:ProjectTitle):
    idle(project_id)
    if not body.title.strip():raise ValueError('Tên bài học không được để trống.')
    store.update(project_id,title=body.title.strip(),title_mode='manual')
    return project_read(project_id)

@app.middleware('http')
async def local_access(request:Request,call_next):
    # Reject cross-origin writes and unexpected Host headers, even on a local server.
    host=request.headers.get('host','').split(':')[0]
    if host not in ['127.0.0.1','localhost','testserver','[']:
        return JSONResponse({'detail':'App chỉ phục vụ trên máy này.'},403)
    origin=request.headers.get('origin')
    if origin and origin not in ['http://127.0.0.1:8765','http://localhost:8765','http://127.0.0.1:5173','http://localhost:5173',f"http://127.0.0.1:{settings().get('APP_PORT','8765')}"]:
        return JSONResponse({'detail':'Nguồn truy cập không hợp lệ.'},403)
    response=await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Referrer-Policy']='no-referrer'
    return response

@app.exception_handler(ValueError)
async def value_error(request,exc):
    return JSONResponse({'detail':str(exc)[:1500]},400)

@app.exception_handler(KeyError)
async def key_error(request,exc):
    return JSONResponse({'detail':'Không tìm thấy tài nguyên.'},404)

@app.exception_handler(store.TrashedProject)
async def trashed_project(request,exc):
    return JSONResponse({'detail':str(exc),'trashed':True},410)

def project_read(project_id):
    project=store.read(project_id)
    project['options']=Options.model_validate(project['options']).model_dump()
    project['jobs']=store.jobs(project_id)
    if project.get('plan'):
        project['time_map']=assembly_spans(project['metadata']['duration'],project['plan']['cuts'],project['plan'].get('pauses',[]))
    return project

def idle(project_id):
    if any(j['status'] in ['queued','running','cancelling'] for j in store.jobs(project_id)):
        raise HTTPException(409,'Dự án đang xử lý. Hãy đợi hoặc hủy tác vụ trước khi chỉnh sửa.')

def create(source:Path,title,options,project_id=None,move=False,job_request=None):
    metadata=probe(source)
    project_id=project_id or store.uid()
    folder=store.folder(project_id)
    target=folder/('source'+source.suffix.lower())
    if move:
        source.replace(target)
    elif source.resolve()!=target.resolve():
        shutil.copy2(source,target)
    values=options.model_dump()
    # Missing fields in OLD projects mean legacy; missing fields on NEW creation mean lesson.
    if 'layout_mode' not in options.model_fields_set:
        values['layout_mode']='lesson'
    if 'background_removal' not in options.model_fields_set:
        values['background_removal']['enabled']=False
    validate_duration(values,metadata['duration'])
    if values['style']=='auto':
        portrait=values['ratio']=='9:16' or values['ratio']=='original' and metadata['height']>metadata['width']
        values['style']='energetic' if portrait else 'education'
    if values.get('layout_mode')=='lesson' and not values.get('video_frames'):
        values['video_frames']={'9:16':VideoFrame().model_dump(),'16:9':VideoFrame().model_dump()}
    # New lesson projects always start with the current teaching layout.
    # Saved/imported versions still decode missing fields as classic.
    if values.get('layout_mode')=='lesson':
        values['landscape_layout']='circle'
        values['portrait_layout']='circle'
        if 'animate_media' not in options.model_fields_set:
            values['animate_media']=True
    project={'id':project_id,'title':title[:120] or 'Bài học mới','source_file':target.name,'original_name':source.name,'metadata':metadata,'options':values,'status':'new','revision':0,'plan':None,'transcript':None,'assets':{},'frames':[],'warnings':[],'preview':None,'export':None,'music_file':None,'created_at':store.now()}
    project['title_mode']='auto' if title.strip() in ['', 'Bài học mới', 'Bài học tiếng Việt'] else 'manual'
    store.save(project)
    store.job_create(project_id,'pipeline',job_request)
    from .retention import sweep
    sweep(protect=project_id)
    return project_read(project_id)

@app.get('/api/health')
def health():
    return {'ok':True,'app':'vietcut','version':app.version,'provider_retry_version':PROVIDER_RETRY_VERSION,'assembly_editor_version':5,'project_titles_version':1,'photo_edges_version':1}

@app.get('/api/projects/{project_id}/waveform')
def editor_waveform(project_id:str):
    from .edit_media import waveform
    project=store.read(project_id)
    return waveform(project,store.folder(project_id))


@app.get('/api/trash')
def trash():
    from .retention import trash_list
    return trash_list()

@app.post('/api/trash/{project_id}/restore')
def restore_trash(project_id:str):
    from .retention import restore
    restore(project_id)
    return project_read(project_id)

@app.post('/api/projects/{project_id}/preview-scene')
def preview_scene(project_id:str,body:PreviewScene):
    from .live_preview import scene
    project=store.read(project_id)
    if project['options'].get('layout_mode')!='lesson':raise ValueError('Xem trực tiếp dùng cho khung bài học.')
    project={**project,'options':body.options.model_dump()}
    return scene(project,store.folder(project_id),body.lesson.model_dump(),body.caption.model_dump() if body.caption else None,body.sequence)

@app.get('/api/matting/status')
def matting_status():
    from .matting import runtime_status
    return runtime_status()

@app.get('/api/settings')
def get_settings():
    config=settings()
    return {'configured':{name:bool(config.get(key)) for name,key in [('groq','GROQ_API_KEY'),('vilao','VILAO_API_KEY'),('pexels','PEXELS_API_KEY')]},'model':config.get('VILAO_MODEL'),'groq_model':config.get('GROQ_MODEL'),'base_url':config.get('VILAO_BASE_URL')}

@app.post('/api/settings/check')
def check():
    return connection_checks()

@app.get('/api/samples')
def samples():
    return [{'filename':p.name,'bytes':p.stat().st_size} for p in ROOT.glob('*.mp4')]

@app.get('/api/projects')
def projects():
    return [{k:p.get(k) for k in ['id','title','metadata','options','status','revision','updated_at','created_at','preview','export']} for p in store.listing() if not p.get('diagnostic')]

@app.post('/api/projects/sample')
def from_sample(body:SampleBody):
    source=ROOT/body.filename
    if source.parent.resolve()!=ROOT.resolve() or source.suffix.lower()!='.mp4' or not source.is_file():
        raise HTTPException(404,'Không tìm thấy video mẫu.')
    return create(source,body.title,body.options)

@app.post('/api/projects')
def upload(file:UploadFile=File(...),title:str=Form('Bài học mới'),options:str=Form('{}')):
    option_values=Options.model_validate_json(options)
    suffix=Path(file.filename or '').suffix.lower()
    if suffix not in ['.mp4','.mov','.mkv','.webm','.m4v']:
        raise ValueError('Hỗ trợ MP4, MOV, MKV, WEBM và M4V.')
    project_id=store.uid()
    path=store.folder(project_id)/('upload'+suffix)
    try:
        with path.open('wb') as out:
            shutil.copyfileobj(file.file,out,length=1024*1024)
        project=create(path,title,option_values,project_id,True)
        store.update(project_id,original_name=file.filename or 'video')
        return project
    except Exception:
        path.unlink(missing_ok=True)
        raise

@app.get('/api/projects/{project_id}')
def get_project(project_id:str):
    return project_read(project_id)

@app.delete('/api/projects/{project_id}')
def delete_project(project_id:str):
    from .retention import archive
    with store.LOCK:
        try:archive(project_id)
        except OSError as exc:
            raise ValueError('Tệp dự án đang được sử dụng. Hãy dừng phát video và thử xoá lại.') from exc
        project=store.read(project_id,True)
    return {'id':project_id,'trashed':True,'purge_after':project['_retention']['purge_after']}

@app.get('/api/projects/{project_id}/frame-geometry')
def frame_geometry(project_id:str):
    from .render import dimensions
    from .templates import geometry
    project=store.read(project_id)
    width,height=dimensions(project,True)
    return {'width':width,'height':height,'geometry':geometry(width,height,project['options'])}

@app.get('/api/projects/{project_id}/audio-level')
def audio_level(project_id:str):
    from .audio import preview_level
    project=store.read(project_id)
    return preview_level(store.folder(project_id)/project['source_file'])

@app.post('/api/projects/{project_id}/jobs/{kind}')
def create_job(project_id:str,kind:Literal['pipeline','preview','export','prepare_speaker','recut','trim_edges','approve_publish']):
    idle(project_id)
    project=store.read(project_id)
    if kind!='pipeline' and not project.get('plan'):
        raise ValueError('Cần tạo phương án dựng trước.')
    return store.job_create(project_id,kind)

@app.get('/api/jobs/{job_id}')
def get_job(job_id:str):
    result=store.job_read(job_id)
    if not result:
        raise HTTPException(404,'Không có tác vụ này.')
    return result

@app.post('/api/jobs/{job_id}/cancel')
def cancel(job_id:str):
    job=store.job_read(job_id)
    if not job:
        raise HTTPException(404,'Không có tác vụ này.')
    if job['status'] in ['queued','running']:
        store.job_update(job_id,status='cancelled' if job['status']=='queued' else 'cancelling',message='Đang dừng xử lý')
    return store.job_read(job_id)

@app.post('/api/jobs/{job_id}/retry')
def retry_photo_job(job_id:str):
    job=store.job_read(job_id)
    if not job or job['kind']!='lesson_photos' or job['status'] not in ['failed','cancelled']:
        raise ValueError('Chỉ thử lại tác vụ bộ ảnh đã dừng hoặc bị lỗi.')
    return store.job_create(job['project_id'],job['kind'],json.loads(job['request']))

@app.post('/api/projects/{project_id}/lessons/{lesson_id}/photo-candidates')
def prepare_photos(project_id:str,lesson_id:str,body:PhotoPoolBody):
    with store.LOCK:
        idle(project_id);project=store.read(project_id)
        if project['revision']!=body.revision:raise HTTPException(409,'Dự án đã đổi. Hãy tải lại trước khi chuẩn bị ảnh.')
        if project['options'].get('layout_mode')!='lesson' or not project.get('plan'):
            raise ValueError('Chức năng này dùng trong khung bài học.')
        if not any(l['id']==lesson_id for l in project['plan'].get('lessons',[])):
            raise HTTPException(404,'Không tìm thấy mục bài học.')
        return store.job_create(project_id,'lesson_photos',{'lesson_id':lesson_id,'generation':store.uid() if body.refresh else 'initial','refresh':body.refresh})

@app.get('/api/projects/{project_id}/photo-layout')
def photo_layout(project_id:str,asset_id:str,ratio:Literal['9:16','16:9','original']='9:16',zoom:float=1,landscape_layout:Literal['classic','circle']|None=None):
    from .photo_layout import layout
    from .templates import geometry
    from .render import dimensions
    project=store.read(project_id);asset=project.get('assets',{}).get(asset_id)
    if not asset or Path(asset['file']).name!=asset['file']:raise HTTPException(404,'Không tìm thấy ảnh.')
    w,h=dimensions({**project,'options':{**project['options'],'ratio':ratio}},False)
    g=geometry(w,h,{**project['options'],**({'landscape_layout':landscape_layout} if landscape_layout else {})});_,_,pw,ph=g['photo']
    with Image.open(store.folder(project_id)/'assets'/asset['file']) as image:
        image=ImageOps.exif_transpose(image)
        return {**layout(*image.size,pw,ph,zoom),'crop_key':'9:16' if g['portrait'] else '16:9'}

@app.get('/api/projects/{project_id}/events')
async def events(project_id:str,request:Request):
    store.read(project_id)
    async def stream():
        previous=''
        while not await request.is_disconnected():
            try:project=store.read(project_id)
            except store.TrashedProject:
                yield 'data: '+json.dumps({'trashed':True,'id':project_id})+'\n\n'
                return
            snapshot={'jobs':store.jobs(project_id),'revision':project['revision'],'status':project['status'],'preview':project.get('preview'),'export':project.get('export')}
            payload=json.dumps(snapshot,ensure_ascii=False)
            if payload!=previous:
                yield 'data: '+payload+'\n\n'
                previous=payload
            else:
                yield ': heartbeat\n\n'
            await asyncio.sleep(1)
    return StreamingResponse(stream(),media_type='text/event-stream',headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})

@app.put('/api/projects/{project_id}/plan')
def save_plan(project_id:str,body:SavePlan):
    with store.LOCK:
        idle(project_id)
        project=store.read(project_id)
        if body.revision!=project['revision']:
            raise HTTPException(409,'Dự án đã đổi ở cửa sổ khác. Hãy tải lại trước khi lưu.')
        from .recut import restore_all_cuts
        proposed=restore_all_cuts(body.plan) if body.options.cut_strength=='none' else body.plan
        plan=validate_plan(proposed,project['metadata']['duration'])
        for visual in [*plan['visuals'],*plan['lessons']]:
            if visual.get('asset_id') and visual['asset_id'] not in project['assets']:
                raise ValueError('Ảnh chưa được tải vào dự án.')
            if any(i not in project['assets'] for i in [*visual.get('photo_candidates',[]),*(visual.get('photo_playlist') or [])]):
                raise ValueError('Bộ ảnh có ảnh chưa được tải vào dự án.')
        worker.version(project)
        options=body.options.model_dump()
        validate_duration(options,project['metadata']['duration'])
        if options['style']=='auto':
            portrait=options['ratio']=='9:16' or options['ratio']=='original' and project['metadata']['height']>project['metadata']['width']
            options['style']='energetic' if portrait else 'education'
        if options['layout_mode']=='lesson':
            if plan['schema_version']!=2:
                raise ValueError('Hãy dùng nút Chuyển sang khung bài học trước.')
            from .templates import validate_text_layout
            validate_text_layout({**project,'options':options},plan)
        store.update(project_id,plan=plan,options=options,revision=project['revision']+1)
        if body.render_preview:store.job_create(project_id,'preview')
    return project_read(project_id)

@app.post('/api/projects/{project_id}/revise')
def revise(project_id:str,body:RevisionBody):
    project=store.read(project_id)
    if not project.get('plan'):
        raise ValueError('Cần có bản dựng trước khi yêu cầu chỉnh lại.')
    return store.job_create(project_id,'revise',body.model_dump())

@app.post('/api/projects/{project_id}/reframe')
def reframe(project_id:str):
    project=store.read(project_id)
    if not project.get('plan'):
        raise ValueError('Cần có bản nhận diện và phương án dựng trước khi chuyển khung.')
    if project['options'].get('layout_mode')=='lesson':
        # A render may fail after the converted plan was committed. Retry without billing AI again.
        return store.job_create(project_id,'preview')
    return store.job_create(project_id,'reframe')

@app.get('/api/projects/{project_id}/versions')
def versions(project_id:str):
    project=store.read(project_id)
    files=sorted((store.folder(project_id)/'versions').glob('v*.json'),reverse=True)
    return [{'revision':project['revision'],'current':True}]+[{'revision':int(p.stem[1:]),'current':False} for p in files]

@app.post('/api/projects/{project_id}/restore')
def restore(project_id:str,body:RestoreBody):
    with store.LOCK:
        idle(project_id)
        project=store.read(project_id)
        path=store.folder(project_id)/'versions'/f'v{body.revision:05}.json'
        if not path.exists():
            raise HTTPException(404,'Không tìm thấy phiên bản.')
        old=json.loads(path.read_text(encoding='utf-8'))
        worker.version(project)
        restored=validate_plan(old['plan'],project['metadata']['duration'])
        if any(i not in project.get('assets',{}) for l in restored.get('lessons',[]) for i in [*l.get('photo_candidates',[]),*(l.get('photo_playlist') or [])]):
            raise ValueError('Phiên bản này tham chiếu bộ ảnh chưa có trong dự án.')
        restored_options=Options.model_validate(old['options']).model_dump()
        validate_duration(restored_options,project['metadata']['duration'])
        store.update(project_id,plan=restored,options=restored_options,revision=project['revision']+1)
        if body.render_preview:store.job_create(project_id,'preview')
    return project_read(project_id)

@app.get('/api/photos/search')
def photos(query:str):
    if not query.strip() or len(query)>200:
        raise ValueError('Từ khóa cần từ 1 đến 200 ký tự.')
    return search_photos(query,per_page=10)

@app.post('/api/projects/{project_id}/photos')
def choose_photo(project_id:str,body:PhotoBody):
    with store.LOCK:
        idle(project_id)
        project=store.read(project_id)
        candidates=search_photos(body.query,per_page=10)
        photo=next((p for p in candidates if p['id']==body.photo_id),None)
        if not photo:
            raise ValueError('Ảnh không còn trong kết quả. Hãy tìm lại.')
        asset=download_photo(photo,store.folder(project_id))
        assets={**project['assets'],asset['id']:asset}
        store.update(project_id,assets=assets)
    return asset

@app.post('/api/projects/{project_id}/image')
def upload_image(project_id:str,file:UploadFile=File(...)):
    idle(project_id)
    project=store.read(project_id)
    folder=store.folder(project_id)/'assets'
    folder.mkdir(exist_ok=True)
    asset_id='upload-'+store.uid()
    path=folder/(asset_id+'.jpg')
    try:
        with Image.open(file.file) as im:
            if im.width*im.height>50_000_000:
                raise ValueError('Ảnh quá lớn. Tối đa 50 megapixel.')
            image=ImageOps.exif_transpose(im).convert('RGB')
            image.thumbnail((2560,2560))
            image.save(path,quality=94)
    except (OSError,Image.DecompressionBombError):
        raise ValueError('Không đọc được ảnh. Hãy chọn JPG, PNG hoặc WEBP.')
    asset={'id':asset_id,'file':path.name,'provider':'upload','photographer':'Bạn cung cấp','url':'','photographer_url':'','alt':file.filename or 'Ảnh tải lên'}
    with store.LOCK:
        project=store.read(project_id)
        store.update(project_id,assets={**project['assets'],asset_id:asset})
    return asset

@app.post('/api/projects/{project_id}/music')
def upload_music(project_id:str,file:UploadFile=File(...)):
    idle(project_id)
    project=store.read(project_id)
    suffix=Path(file.filename or '').suffix.lower()
    if suffix not in ['.mp3','.wav','.m4a','.aac','.ogg','.flac']:
        raise ValueError('Chọn nhạc MP3, WAV, M4A, AAC, OGG hoặc FLAC.')
    filename='music-'+store.uid()+suffix
    path=store.folder(project_id)/filename
    with path.open('wb') as out:
        shutil.copyfileobj(file.file,out,length=1024*1024)
    worker.version(project)
    store.update(project_id,music_file=filename,revision=project['revision']+1)
    if project.get('plan'):
        store.job_create(project_id,'preview')
    return project_read(project_id)

@app.delete('/api/projects/{project_id}/music')
def remove_music(project_id:str):
    idle(project_id)
    project=store.read(project_id)
    worker.version(project)
    store.update(project_id,music_file=None,revision=project['revision']+1)
    if project.get('plan'):
        store.job_create(project_id,'preview')
    return project_read(project_id)

@app.get('/api/projects/{project_id}/media/{relative:path}')
def media(project_id:str,relative:str):
    store.read(project_id)
    folder=store.folder(project_id).resolve()
    path=(folder/relative).resolve()
    if not path.is_relative_to(folder) or not path.is_file() or path.suffix.lower() not in ['.mp4','.mov','.mkv','.webm','.m4v','.jpg','.png','.srt','.wav','.mp3','.json']:
        raise HTTPException(404,'Không tìm thấy tệp.')
    return FileResponse(path)

@app.get('/api/projects/{project_id}/matting/frame')
def matting_frame(project_id:str,time:float=0,background:Literal['cream','black','white']='cream',before:bool=False):
    from .config import binary
    if not math.isfinite(time):raise ValueError('Mốc thời gian không hợp lệ.')
    project=store.read(project_id);folder=store.folder(project_id)
    at=max(0,min(time,project['metadata']['duration']-1/30))
    frame=max(0,min(math.ceil(project['metadata']['duration']*30)-1,round(at*30)))
    args=[binary('ffmpeg'),'-hide_banner','-loglevel','error','-threads','2','-filter_complex_threads','1']
    if before:
        args+=['-ss',str(at),'-i',str(folder/project['source_file']),'-vf','scale=640:640:force_original_aspect_ratio=decrease']
    else:
        result=project.get('matting')
        if not result:raise HTTPException(404,'Chưa có kết quả xóa phông. Lưu và dựng xem trước trước khi so sánh.')
        # Never trust a saved path from an imported project. Import drops generated result metadata.
        code=result.get('layer_code',result.get('code',''))
        import re
        if not re.fullmatch(r'[a-f0-9]{24}',code):raise ValueError('Bộ nhớ đệm không hợp lệ.')
        part=folder/'matting'/code/f'{frame//600:05}'
        if not (part/'complete.json').is_file():raise HTTPException(404,'Đoạn xóa phông này chưa hoàn tất.')
        local=frame%600;w,h=result['identity']['size'];color={'cream':result['identity']['paper'],'black':'#000000','white':'#ffffff'}[background]
        # H.264 and FFV1 have different time bases. Exact frame trims avoid a blank
        # overlay when timestamp seeking skips the last alpha or offsets the streams.
        trim=f'trim=start_frame={local}:end_frame={local+1},setpts=PTS-STARTPTS'
        args+=['-i',str(part/'foreground.mp4'),'-i',str(part/'alpha.mkv'),'-f','lavfi','-i',f'color=c={color}:s={w}x{h}:r=30','-filter_complex',f'[0:v]{trim}[f];[1:v]{trim}[a];[f][a]alphamerge[fg];[2:v][fg]overlay=shortest=1,scale=640:640:force_original_aspect_ratio=decrease[out]','-map','[out]']
    args+=['-frames:v','1','-f','image2pipe','-c:v','png','pipe:1']
    output=subprocess.run(args,capture_output=True,timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if output.returncode:raise ValueError('Chưa đọc được khung hình; thử một mốc gần đó.')
    return Response(output.stdout,media_type='image/png',headers={'Cache-Control':'no-store'})

@app.get('/api/projects/{project_id}/download/{kind}')
def download(project_id:str,kind:Literal['video','vi','en','project','credits']):
    project=store.read(project_id)
    result=project.get('export') or project.get('preview')
    if not result:
        raise HTTPException(404,'Chưa có bản dựng để tải.')
    folder=store.folder(project_id)
    if kind=='project':
        target=folder/'project-backup.zip'
        portable={k:v for k,v in project.items() if k!='matting'}
        store.atomic_json(folder/'project.json',portable)
        with zipfile.ZipFile(target,'w',zipfile.ZIP_DEFLATED) as archive:
            for p in [folder/'project.json',folder/project['source_file']]:
                archive.write(p,p.relative_to(folder))
            transcript_path=folder/'transcript.json'
            if transcript_path.exists():
                archive.write(transcript_path,'transcript.json')
            for directory in ['assets','versions','frames']:
                for p in (folder/directory).glob('*'):
                    if p.is_file() and p.suffix.lower() in ['.jpg','.jpeg','.png','.json']:
                        archive.write(p,p.relative_to(folder))
            if project.get('music_file'):
                archive.write(folder/project['music_file'],project['music_file'])
        return FileResponse(target,filename=basename(project)+'-project.zip')
    relative=result['file'] if kind=='video' else result['folder']+'/'+('subtitles.'+kind+'.srt' if kind in ['vi','en'] else 'credits.json')
    path=folder/relative
    if not path.exists():
        raise HTTPException(404,'Không tìm thấy bản xuất.')
    return FileResponse(path,filename=video_filename(project) if kind=='video' else basename(project)+('.'+kind+'.srt' if kind in ['vi','en'] else '-credits.json'))

@app.post('/api/projects/import')
def import_project(file:UploadFile=File(...)):
    project_id=store.uid()
    folder=store.folder(project_id)
    temp=folder/'incoming.zip'
    with temp.open('wb') as out:
        shutil.copyfileobj(file.file,out,length=1024*1024)
    try:
        with zipfile.ZipFile(temp) as archive:
            if sum(i.file_size for i in archive.infolist())>15_000_000_000:
                raise ValueError('Dự án quá lớn.')
            for info in archive.infolist():
                target=(folder/info.filename).resolve()
                if not target.is_relative_to(folder.resolve()) or info.is_dir():
                    if info.is_dir() and target.is_relative_to(folder.resolve()):
                        continue
                    raise ValueError('Tệp dự án có đường dẫn không hợp lệ.')
                if not (info.filename in ['project.json','transcript.json'] or info.filename.startswith(('source.','music-','assets/','versions/','frames/'))):
                    raise ValueError('Tệp dự án chứa dữ liệu không hỗ trợ.')
                target.parent.mkdir(parents=True,exist_ok=True)
                with archive.open(info) as source,target.open('wb') as dest:
                    shutil.copyfileobj(source,dest,length=1024*1024)
        project=json.loads((folder/'project.json').read_text(encoding='utf-8'))
        project.pop('_retention',None)
        project.pop('diagnostic',None)
        project['origin_created_at']=project.get('origin_created_at') or project.get('created_at')
        project['created_at']=store.now()
        source=(folder/project['source_file']).resolve()
        if not source.is_relative_to(folder.resolve()) or not source.name.startswith('source.'):
            raise ValueError('Đường dẫn video nguồn không hợp lệ.')
        metadata=probe(source)
        project.update(id=project_id,metadata=metadata,status='ready',preview=None,export=None,jobs=[],frames=[],options=Options.model_validate(project['options']).model_dump())
        project.pop('matting',None)
        validate_duration(project['options'],metadata['duration'])
        if project.get('plan'):
            project['plan']=validate_plan(project['plan'],metadata['duration'])
        for asset in project.get('assets',{}).values():
            if Path(asset['file']).name!=asset['file']:
                raise ValueError('Đường dẫn ảnh không hợp lệ.')
        if project.get('plan'):
            for lesson in project['plan'].get('lessons',[]):
                if any(i not in project.get('assets',{}) for i in [*lesson.get('photo_candidates',[]),*(lesson.get('photo_playlist') or [])]):
                    raise ValueError('Bộ ảnh trong ZIP thiếu dữ liệu ảnh.')
        if project.get('music_file') and Path(project['music_file']).name!=project['music_file']:
            raise ValueError('Đường dẫn nhạc không hợp lệ.')
        store.save(project)
        store.job_create(project_id,'preview' if project.get('plan') else 'pipeline')
        from .retention import sweep
        sweep(protect=project_id)
        return project_read(project_id)
    except (zipfile.BadZipFile,KeyError,json.JSONDecodeError):
        raise ValueError('Không đọc được dự án VietCut.')
    finally:
        temp.unlink(missing_ok=True)

class ThumbnailBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    lesson_id: str | None=None
    en: str=Field(max_length=1000)
    vi: str=Field(max_length=800)
    asset_id: str | None=None
    crop: PhotoCrop=Field(default_factory=PhotoCrop)


def thumbnail_response(project_id, draft=None):
    from .thumbnail import render_thumbnail
    project=store.read(project_id)
    try:
        content=render_thumbnail(project, store.folder(project_id), draft)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(422, 'Không đọc được ảnh. Hãy chọn ảnh minh hoạ khác.') from exc
    return Response(content, media_type='image/png', headers={
        'Content-Disposition': 'attachment; filename="'+basename(project)+'-thumbnail.png"',
        'Cache-Control': 'no-store'})


@app.get('/api/projects/{project_id}/thumbnail')
def thumbnail(project_id: str):
    return thumbnail_response(project_id)


@app.post('/api/projects/{project_id}/thumbnail')
def thumbnail_draft(project_id: str, body: ThumbnailBody):
    return thumbnail_response(project_id, body.model_dump())


if (ROOT/'dist').exists():
    app.mount('/',StaticFiles(directory=ROOT/'dist',html=True),name='frontend')
