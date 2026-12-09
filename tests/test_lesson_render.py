import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from PIL import Image,ImageChops,ImageStat
from backend.media import ffmpeg
from backend.render import render
from backend.config import binary
from backend.templates import geometry

class Context:
    kind='preview'
    def __init__(self,folder):self.folder=folder
    def check(self):pass
    def progress(self,*args):pass

class LessonRenderTests(unittest.TestCase):
    def test_speaker_padding_is_flat_cream_not_a_second_video(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp);ffmpeg(['-f','lavfi','-i','color=c=blue:size=180x320:rate=30','-f','lavfi','-i','sine=frequency=330:sample_rate=48000','-t','1','-c:v','libx264','-c:a','aac',folder/'source.mp4'])
            p={'metadata':{'duration':1,'width':180,'height':320},'options':{'ratio':'9:16','layout_mode':'lesson','subtitles':'off','sfx':False},'source_file':'source.mp4','assets':{},'revision':1,'frames':[{'face':{'x':.3,'y':.15,'w':.4,'h':.65}}]}
            plan={'schema_version':2,'lessons':[{'id':'l','start':0,'end':1,'vi':'Xin chào','en':'Hello','chunks':[]}],'captions':[],'cuts':[],'visuals':[]}
            result=render(p,plan,{},Context(folder),True)
            ffmpeg(['-ss',.3,'-i',folder/result['file'],'-frames:v',1,folder/'check.png'])
            x,y,w,h=geometry(result['width'],result['height'])['speaker']
            with Image.open(folder/'check.png') as image:
                for xx in [x+12,x+w-12]:
                    rgb=image.getpixel((xx,y+h//2))
                    self.assertLess(max(abs(a-b) for a,b in zip(rgb,(251,245,233))),12)

    def test_static_content_across_20_second_chunks_with_cut_and_captions(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp);(folder/'assets').mkdir()
            Image.new('RGB',(400,300),'#88aa77').save(folder/'assets/p.jpg')
            ffmpeg(['-f','lavfi','-i','testsrc2=size=320x180:rate=30','-f','lavfi','-i','sine=frequency=330:sample_rate=48000','-t','24','-c:v','libx264','-c:a','aac',folder/'source.mp4'])
            project={'metadata':{'duration':24,'width':320,'height':180},'options':{'ratio':'16:9','layout_mode':'lesson','subtitles':'bilingual','sfx':False},'source_file':'source.mp4','assets':{'p':{'file':'p.jpg'}},'revision':1,'frames':[]}
            plan={'schema_version':2,'lessons':[{'id':'l','start':0,'end':24,'vi':'Xin chào!','en':'Hello!','chunks':[],'asset_id':'p'}],'captions':[{'id':'a','start':0,'end':3,'vi':'Lặp lại theo mình','en':'Repeat after me'},{'id':'b','start':21,'end':24,'vi':'Đến lượt bạn','en':'Your turn'}],'cuts':[{'id':'cut','start':10,'end':12,'enabled':True}],'visuals':[]}
            result=render(project,plan,{},Context(folder),True)
            output=folder/result['file']
            data=json.loads(subprocess.run([binary('ffprobe'),'-v','error','-show_format','-show_streams','-of','json',str(output)],check=True,capture_output=True).stdout)
            self.assertAlmostEqual(float(data['format']['duration']),22,delta=.1)
            self.assertEqual(next(s for s in data['streams'] if s['codec_type']=='audio')['channels'],2)
            for i,at in enumerate([1,21]):ffmpeg(['-ss',at,'-i',output,'-frames:v','1',folder/f'f{i}.png'])
            x,y,w,h=geometry(result['width'],result['height'])['photo']
            with Image.open(folder/'f0.png') as a,Image.open(folder/'f1.png') as b:
                diff=ImageChops.difference(a.crop((x+10,y+10,x+w-10,y+h-10)),b.crop((x+10,y+10,x+w-10,y+h-10)))
                self.assertLess(sum(ImageStat.Stat(diff).mean)/3,2.5)
            self.assertEqual(result['layout_mode'],'lesson')
            project['revision']=2
            reused=render(project,plan,{},Context(folder),True)
            self.assertEqual(reused['digest'],result['digest'])
            self.assertEqual(reused['revision'],2)

    def test_animated_multi_photo_and_text_layers_render(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp);(folder/'assets').mkdir()
            Image.new('RGB',(400,300),'#2a8c55').save(folder/'assets/p1.jpg')
            Image.new('RGB',(400,300),'#c85232').save(folder/'assets/p2.jpg')
            ffmpeg(['-f','lavfi','-i','testsrc2=size=320x180:rate=30','-f','lavfi','-i','sine=frequency=330:sample_rate=48000','-t','7','-c:v','libx264','-c:a','aac',folder/'source.mp4'])
            project={'metadata':{'duration':7,'width':320,'height':180},'options':{'ratio':'9:16','layout_mode':'lesson','portrait_layout':'circle','animate_media':True,'photo_interval':3.0,'subtitles':'bilingual','sfx':False},'source_file':'source.mp4','assets':{'p1':{'file':'p1.jpg'},'p2':{'file':'p2.jpg'}},'revision':1,'frames':[]}
            plan={'schema_version':2,'lessons':[{'id':'l','start':0,'end':7,'vi':'Cà phê sữa đá','en':'Iced milk coffee','chunks':[{'vi':'Cà phê','en':'Coffee'}],'asset_id':'p1','photo_candidates':['p1','p2']}],'captions':[{'id':'a','start':0.5,'end':3.5,'vi':'Đọc theo mình','en':'Repeat after me'}],'cuts':[],'visuals':[]}
            result=render(project,plan,{},Context(folder),True)
            output=folder/result['file']
            data=json.loads(subprocess.run([binary('ffprobe'),'-v','error','-show_format','-of','json',str(output)],check=True,capture_output=True).stdout)
            self.assertAlmostEqual(float(data['format']['duration']),7,delta=.15)
            for i,at in enumerate([1.0,4.5]):ffmpeg(['-ss',at,'-i',output,'-frames:v','1',folder/f'anim{i}.png'])
            x,y,w,h=geometry(result['width'],result['height'],project['options'])['photo']
            with Image.open(folder/'anim0.png') as a,Image.open(folder/'anim1.png') as b:
                diff=ImageChops.difference(a.crop((x+20,y+20,x+w-20,y+h-20)),b.crop((x+20,y+20,x+w-20,y+h-20)))
                self.assertGreater(sum(ImageStat.Stat(diff).mean)/3,30)

    def test_animated_render_with_many_subtitles_completes_without_stall(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp);(folder/'assets').mkdir()
            Image.new('RGB',(400,300),'#2a8c55').save(folder/'assets/p1.jpg')
            Image.new('RGB',(400,300),'#c85232').save(folder/'assets/p2.jpg')
            ffmpeg(['-f','lavfi','-i','testsrc2=size=320x180:rate=30','-f','lavfi','-i','sine=frequency=330:sample_rate=48000','-t','8','-c:v','libx264','-c:a','aac',folder/'source.mp4'])
            project={'metadata':{'duration':8,'width':320,'height':180},'options':{'ratio':'9:16','layout_mode':'lesson','portrait_layout':'circle','animate_media':True,'photo_interval':3.0,'subtitles':'bilingual','sfx':False},'source_file':'source.mp4','assets':{'p1':{'file':'p1.jpg'},'p2':{'file':'p2.jpg'}},'revision':1,'frames':[]}
            captions=[{'id':f'c{i}','start':i*1.0,'end':(i+1)*1.0,'vi':f'Câu {i+1}','en':f'Line {i+1}'} for i in range(8)]
            plan={'schema_version':2,'lessons':[{'id':'l','start':0,'end':8,'vi':'Xin chào','en':'Hello','chunks':[{'vi':'Chào','en':'Hi'}],'asset_id':'p1','photo_candidates':['p1','p2']}],'captions':captions,'cuts':[],'visuals':[]}
            result=render(project,plan,{},Context(folder),True)
            output=folder/result['file']
            self.assertTrue(output.is_file())
            data=json.loads(subprocess.run([binary('ffprobe'),'-v','error','-show_format','-of','json',str(output)],check=True,capture_output=True).stdout)
            self.assertAlmostEqual(float(data['format']['duration']),8,delta=.15)

    def test_animated_subtitle_near_120ms_avoids_scientific_notation_fade_error(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp);(folder/'assets').mkdir()
            Image.new('RGB',(400,300),'#2a8c55').save(folder/'assets/p1.jpg')
            ffmpeg(['-f','lavfi','-i','testsrc2=size=320x180:rate=30','-f','lavfi','-i','sine=frequency=330:sample_rate=48000','-t','16','-c:v','libx264','-c:a','aac',folder/'source.mp4'])
            project={'metadata':{'duration':16,'width':320,'height':180},'options':{'ratio':'9:16','layout_mode':'lesson','portrait_layout':'circle','animate_media':True,'photo_interval':5.0,'subtitles':'bilingual','sfx':False},'source_file':'source.mp4','assets':{'p1':{'file':'p1.jpg'}},'revision':1,'frames':[]}
            # Reproduce sub_dur = 15.08666666666667 - 14.966666666666669 = 0.120000000000001 -> out_st ~ 9.99e-16.
            captions=[
                {'id':'c1','start':0.04666666666666597,'end':4.4866666666666655,'vi':'Xin chào','en':'Hello'},
                {'id':'c2','start':14.966666666666669,'end':15.08666666666667,'vi':'Vâng','en':'Yes'},
            ]
            plan={'schema_version':2,'lessons':[{'id':'l','start':0,'end':16,'vi':'Xin chào','en':'Hello','chunks':[],'asset_id':'p1'}],'captions':captions,'cuts':[],'visuals':[]}
            result=render(project,plan,{},Context(folder),True)
            self.assertTrue((folder/result['file']).is_file())

if __name__=='__main__':unittest.main()
