import json
import threading
import time
from . import store
from .media import Cancelled, extract_frames
from .providers import transcribe, analyze, fetch_assets
from .render import render
from .lessons import analyze_lessons,fetch_lesson_assets

def prepared_render(project,plan,transcript,context,preview):
    from .matting import ensure_matting
    result=ensure_matting(project,context)
    if result:
        store.update(project['id'],matting=result)
        # Only this rendering copy uses the composition; the project still owns the original source.
        project={**project,'render_source_file':result['file'],'matting':result}
        class RenderProgress:
            def __init__(self,original):self.original=original
            def __getattr__(self,name):return getattr(self.original,name)
            def progress(self,value,message):
                low=78 if context.kind in ['pipeline','revise','reframe'] else 0
                base=store.job_read(context.job_id)['progress']
                self.original.progress(max(base,88+(value-low)*11/(100-low)) if low else max(base,56+value*.43),message)
        return render(project,plan,transcript,RenderProgress(context),preview)
    return render(project,plan,transcript,context,preview)

class Context:
    def __init__(self, job):
        self.job_id=job['id']
        self.project_id=job['project_id']
        self.kind=job['kind']
        self.folder=store.folder(self.project_id)

    def check(self):
        job=store.job_read(self.job_id)
        if not job or job['status'] in ['cancelled','cancelling']:
            raise Cancelled('Đã hủy tác vụ')

    def progress(self, value, message):
        self.check()
        previous=store.job_read(self.job_id)['progress']
        store.job_update(self.job_id,progress=max(previous,max(0,min(100,value))),message=message)

def version(project):
    if project.get('plan'):
        path=store.folder(project['id'])/'versions'
        path.mkdir(exist_ok=True)
        store.atomic_json(path/f"v{project['revision']:05}.json",{'plan':project['plan'],'options':project['options'],'revision':project['revision']})

def execute(job):
    context=Context(job)
    project=store.read(job['project_id'])
    request=json.loads(job['request'])
    store.update(project['id'],status='working')
    if job['kind']=='auto_save':
        from .automation import publish
        publish(project,context,request['automation_hash'])
        store.update(project['id'],status='ready')
    elif job['kind']=='recut':
        from .recut import recut
        plan=recut(project,context)
        context.check();version(project)
        store.update(project['id'],plan=plan,revision=project['revision']+1,status='ready')
    elif job['kind']=='prepare_speaker':
        from .matting import ensure_matting
        result=ensure_matting(project,context)
        store.update(project['id'],matting=result,status='ready')
    elif job['kind']=='trim_edges':
        from .recut import trim_edges
        plan=trim_edges(project,context)
        context.check()
        if plan!=project['plan']:
            version(project)
            store.update(project['id'],plan=plan,revision=project['revision']+1,status='ready')
        else:store.update(project['id'],status='ready')
    elif job['kind']=='lesson_photos':
        from .photo_pools import prepare_pool,apply_pool
        import copy
        plan=copy.deepcopy(project['plan'])
        lesson=next((l for l in plan['lessons'] if l['id']==request['lesson_id']),None)
        if not lesson:raise ValueError('Mục bài học không còn tồn tại.')
        assets,ids,notes=prepare_pool(project,lesson,context,request['generation'],request['refresh'])
        apply_pool(lesson,ids,assets)
        context.check()
        if plan!=project['plan']:
            version(project)
            project=store.update(project['id'],plan=plan,assets=assets,revision=project['revision']+1,warnings=notes)
        else:project=store.update(project['id'],assets=assets,warnings=notes)
        result=prepared_render(project,plan,project.get('transcript',{}),context,True)
        store.update(project['id'],preview=result,status='ready')
    elif job['kind'] in ['pipeline','revise','reframe']:
        context.progress(3,'Chuẩn bị âm thanh và khung hình')
        frames=extract_frames(context.folder/project['source_file'],context.folder,project['metadata'],context)
        project=store.update(project['id'],frames=frames)
        transcript=transcribe(project,context)
        project=store.update(project['id'],transcript=transcript)
        if job['kind'] in ['revise','reframe'] or not project.get('plan'):
            if job['kind']=='reframe':
                project={**project,'options':{**project['options'],'layout_mode':'lesson'}}
                plan=project['plan'];warnings=[];vision=project.get('vision_supported',False)
            else:
                plan,warnings,vision=analyze(project,transcript,frames,context,request.get('prompt',''),project.get('plan') if job['kind']=='revise' else None)
            if project['options'].get('layout_mode')=='lesson':
                plan=analyze_lessons(project,plan,transcript,context,project.get('plan'),request.get('prompt',''))
                assets,photo_warnings=fetch_lesson_assets(project,plan,context,vision)
                from .templates import validate_text_layout
                validate_text_layout({**project,'assets':assets},plan)
            else:
                assets,photo_warnings=fetch_assets(project,plan,context,vision)
            plan['pauses']=(project.get('plan') or {}).get('pauses',[])
            # New initial plans use the shared policy before committing a revision.
            # Retry/export/revise of saved projects must not silently change their cuts.
            if job['kind']=='pipeline' and not project.get('plan'):
                from .recut import recut
                plan=recut({**project,'plan':plan},context)
                context.check()
            # For a conversion, save the previous layout before changing options.
            version(store.read(project['id']) if job['kind']=='reframe' else project)
            project=store.update(project['id'],plan=plan,options=project['options'],assets=assets,warnings=warnings+photo_warnings,vision_supported=vision,revision=project['revision']+1)
        else:
            plan=project['plan']
        if project.get('title_mode')=='auto':
            from .seo import lesson_title
            project=store.update(project['id'],title=lesson_title(project))
        automatic=bool(request.get('automation_hash'))
        result=prepared_render(project,plan,transcript,context,True)
        project=store.update(project['id'],preview=result,status='ready')
        if automatic:
            from .automation import mark_draft_ready
            mark_draft_ready(request['automation_hash'])
    elif job['kind'] in ['preview','export']:
        if not project.get('plan'):
            raise ValueError('Dự án chưa có phương án dựng.')
        context.progress(1,'Chuẩn bị khung hình dự án')
        frames=extract_frames(context.folder/project['source_file'],context.folder,project['metadata'],context)
        project=store.update(project['id'],frames=frames)
        preview=job['kind']=='preview'
        result=prepared_render(project,project['plan'],project.get('transcript',{}),context,preview)
        project=store.update(project['id'],**{'preview' if preview else 'export':result,'status':'ready'})
        if not preview:
            from .automation import output_record,publish_edited
            output_record(context.folder/result['file'])
            published=publish_edited(project,context)
            if published:store.update(project['id'],export={**result,'published_file':published})
    elif job['kind']=='approve_publish':
        if not project.get('plan'):
            raise ValueError('Dự án chưa có phương án dựng.')
        from . import automation, seo, youtube
        source_hash=automation.digest(context.folder/project['source_file'])
        existing=project.get('export')
        if existing and existing.get('revision')==project['revision'] and (context.folder/existing['file']).is_file():
            result=existing
        else:
            context.progress(2,'Đang xuất video Full HD để duyệt và đăng')
            result=prepared_render(project,project['plan'],project.get('transcript',{}),context,False)
            project=store.update(project['id'],export=result,status='ready')
            automation.output_record(context.folder/result['file'])
        export_path=context.folder/result['file']
        export_hash=automation.digest(export_path)
        cfg=automation.config()
        publish_hour=cfg.get('youtube_publish_hour','19:00')
        headless=bool(cfg.get('youtube_headless',True))
        scheduled_date=youtube.next_available_slot(request.get('start_date'))
        project=youtube.ensure_english_summary(project,context=context)
        video_title,video_desc=youtube.build_youtube_metadata(project)
        youtube.check_duplicate(source_hash,export_hash,title=video_title)
        uploaded=youtube.upload_and_schedule(export_path,video_title,video_desc,scheduled_date,publish_hour,context,start_date=request.get('start_date'),headless=headless)
        final_date=uploaded.get('scheduled_date') or scheduled_date
        record=youtube.record_upload(project['id'],source_hash,export_hash,final_date,publish_hour,video_title,'scheduled',uploaded.get('video_url',''))
        store.update(project['id'],youtube=record,status='ready')
    else:
        raise ValueError('Tác vụ không hợp lệ')

def loop():
    while True:
        queued=sorted([j for j in store.jobs() if j['status']=='queued'],key=lambda j:j['created'])
        if not queued:
            time.sleep(.5)
            continue
        job=queued[0]
        if store.job_read(job['id'])['status']!='queued':
            continue
        store.job_update(job['id'],status='running',message='Bắt đầu xử lý',error=None)
        try:
            execute(job)
            # A late cancellation cannot turn a cancelled job into success.
            if store.job_read(job['id'])['status'] in ['cancelled','cancelling']:
                raise Cancelled()
            store.job_update(job['id'],status='succeeded',progress=100,message='Hoàn tất')
        except Cancelled as exc:
            store.job_update(job['id'],status='cancelled',message='Đã hủy; kết quả từng bước vẫn được giữ')
            store.update(job['project_id'],status='ready' if store.read(job['project_id']).get('plan') else 'new')
            from .automation import job_failed
            job_failed(job,exc)
        except Exception as exc:
            # Provider exceptions are sanitized; never log request headers or .env.
            message=str(exc)[:2500]
            store.job_update(job['id'],status='failed',message='Chưa hoàn tất',error=message)
            store.update(job['project_id'],status='error')
            from .automation import job_failed
            job_failed(job,exc)
        finally:
            from .retention import sweep
            sweep()

def start():
    thread=threading.Thread(target=loop,name='vietcut-worker',daemon=True)
    thread.start()
    return thread
