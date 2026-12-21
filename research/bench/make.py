import json,subprocess,random,io,os,html
from PIL import Image,ImageFilter,ImageDraw,ImageOps
import numpy as np
Image.init()
EDGE=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
EN="""The tenant shall pay the rent on the first working day of every month. Invoice 48213 dated 14 March 2026 amounts to 12,750.60 and includes a service charge of 1,385.25 for the second quarter. Payments received after 30 days carry interest of 4.5 percent.
The landlord keeps the building in good repair, including the roof, the lifts and the heating. Requests for repair are sent in writing to the office in room 307 and answered within 10 working days. Urgent requests may be made by telephone at any hour.
Either party may end this agreement with 90 days of notice. The deposit of 25,500.00 is returned within 21 days after the keys are handed over, less the cost of any damage. Meter readings of 60,418 and 7,296 were noted on the day of signature.
The schedule attached to this agreement lists the furniture, its condition and its value. Any change to the schedule must be signed by both parties. Copies are kept for 7 years in the archive of the head office.""".split("\n")
AR="""يدفع المستأجر الإيجار في أول يوم عمل من كل شهر. تبلغ قيمة الفاتورة رقم 48213 المؤرخة في 14 مارس 2026 مبلغ 12750 وتشمل رسوم الخدمة عن الربع الثاني من السنة.
يحافظ المالك على المبنى في حالة جيدة بما في ذلك السقف والمصاعد والتدفئة. ترسل طلبات الصيانة كتابة إلى المكتب في الغرفة 307 ويتم الرد عليها خلال 10 أيام عمل.
يجوز لأي من الطرفين إنهاء هذا العقد بإشعار مدته 90 يوما. يعاد مبلغ التأمين خلال 21 يوما من تسليم المفاتيح بعد خصم تكلفة أي ضرر.
يبين الجدول المرفق بهذا العقد الأثاث وحالته وقيمته. يجب أن يوقع الطرفان على أي تغيير في الجدول. تحفظ النسخ لمدة 7 سنوات في أرشيف المكتب الرئيسي.""".split("\n")
FR=["Le locataire règle le loyer dès le premier jour ouvré de chaque mois. Les intérêts de retard s'élèvent à 4,5 pour cent après trente jours. Le propriétaire entretient l'immeuble, y compris la toiture, l'ascenseur et le chauffage. Les demandes de réparation sont adressées par écrit au bureau, où elles reçoivent une réponse sous dix jours. Le dépôt de garantie est restitué après la remise des clés, déduction faite des dégâts éventuels."]
random.seed(5)
ROWS=[(f"{1000+i}",random.choice(["Paper","Toner","Chairs","Lamps","Cables"]),str(random.randint(2,90)),f"{random.randint(100,9999)}.{random.randint(10,99)}") for i in range(24)]
def page(name,body,css="",dirn="ltr"):
    open(name+".html","w",encoding="utf-8").write(f"<meta charset=utf-8><style>*{{box-sizing:border-box}}body{{margin:0;width:1240px;height:1754px;padding:130px 120px;background:#fff;font:23px/1.5 Arial;{css}}}td{{border:2px solid #000;padding:4px 14px}}table{{border-collapse:collapse}}</style><body dir={dirn}>{body}")
    subprocess.run([EDGE,"--headless","--disable-gpu","--hide-scrollbars","--force-device-scale-factor=2",f"--user-data-dir={os.getcwd()}\\prof","--window-size=1240,1754",f"--screenshot={os.getcwd()}\\{name}.png",f"file:///{os.getcwd()}/{name}.html".replace("\\","/")],capture_output=True)
    import time
    for _ in range(100):
        time.sleep(.3)
        try: return Image.open(name+".png").convert("L")
        except OSError: pass
    raise SystemExit("no picture "+name)      # 2480 x 3508 = A4 at 300 dpi
P=lambda t:"".join(f"<p>{html.escape(x)}</p>" for x in t)
truth={}
def out(name,im,dpi,text,mode=None):
    im.save(f"{name}.pdf",resolution=dpi); truth[name]=text
def res(im,dpi): return im.resize((round(im.width*dpi/300),round(im.height*dpi/300)),Image.LANCZOS)
rng=np.random.default_rng(3)
def noise(im,s): return Image.fromarray(np.clip(np.asarray(im,float)+rng.normal(0,s,(im.height,im.width)),0,255).astype("uint8"))
def salt(im,p):
    a=np.asarray(im).copy(); m=rng.random(a.shape); a[m<p/2]=0; a[m>1-p/2]=255; return Image.fromarray(a)
def faint(im,lv): return im.point(lambda v:int(lv+(255-lv)*v/255))
def jpg(im,q): b=io.BytesIO(); im.save(b,"JPEG",quality=q); return Image.open(b).convert("L")
def phone(im):
    w,h=im.size; a=im.transform((w,h),Image.PERSPECTIVE,(1.06,0.07,-120,0.02,1.07,-110,0.000015,0.00002),Image.BICUBIC,fillcolor=90)
    g=np.linspace(0.55,1,w)[None,:]*np.linspace(1,0.75,h)[:,None]; a=Image.fromarray((np.asarray(a)*g).astype("uint8"))
    return jpg(noise(res(a.filter(ImageFilter.GaussianBlur(1.5)),200),6),60)
for L,t,d in (("en",EN,"ltr"),("ar",AR,"rtl")):
    b=page("b_"+L,P(t),"",d); T=" ".join(t)
    out(f"{L} 01 clean, 300 dpi",b,300,T)
    for k,x in ((2,200),(3,150),(4,100),(5,75)): out(f"{L} 0{k} clean, {x} dpi",res(b,x),x,T)
    for k,x in ((6,1),(7,3),(8,7)): out(f"{L} 0{k} crooked by {x} degrees",b.rotate(x,Image.BICUBIC,fillcolor=255),300,T)
    out(f"{L} 10 sideways",b.rotate(90,expand=True),300,T); out(f"{L} 11 upside down",b.rotate(180),300,T)
    out(f"{L} 12 office scan, light noise, jpeg",jpg(noise(res(b.filter(ImageFilter.GaussianBlur(1)),200),12),50),200,T)
    out(f"{L} 13 speckled copy",salt(res(b,200),0.04),200,T)
    out(f"{L} 14 faint print",noise(faint(res(b,200),170),8),200,T)
    out(f"{L} 15 fax, black and white 200x100 dpi",res(b,200).resize((1654,1170)).resize((1654,2339)).point(lambda v:255*(v>128)),200,T)
    out(f"{L} 16 out of focus",b.filter(ImageFilter.GaussianBlur(5)),300,T)
    out(f"{L} 17 phone photo, shadow and angle",phone(b),200,T)
    s=page("s_"+L,P(t),"font-size:13px;",d); out(f"{L} 18 small print 6 pt, 300 dpi",s,300,T); out(f"{L} 19 small print 6 pt, 150 dpi",res(s,150),150,T)
    out(f"{L} 20 white on dark",ImageOps.invert(b),300,T)
    m=b.copy().convert("RGB"); dr=ImageDraw.Draw(m); [dr.ellipse((700-i,500-i,1500+i,1300+i),outline=(120,120,160)) for i in range(14)]; [dr.line((600,900+i,1700,620+i),fill=(90,90,150),width=3) for i in range(0,60,20)]
    out(f"{L} 21 stamp and lines over text",m.convert("L"),300,T)
c=page("c",P(EN),"column-count:2;column-gap:60px;font-size:20px;column-fill:auto;height:1100px"); out("en 30 two columns",c,300," ".join(EN))
h=page("h",P(EN[:3]),"font-family:'Ink Free','Segoe Script';font-size:30px"); out("en 31 handwriting style font",h,300," ".join(EN[:3]))
f=page("f",P(FR)); out("fr 32 French with the English model",f,300," ".join(FR))
tt="<table>"+"".join("<tr>"+"".join(f"<td>{x}</td>" for x in r)+"</tr>" for r in ROWS)+"</table>"
out("en 33 table with lines",page("t1",tt),300," ".join(" ".join(r) for r in ROWS))
out("en 34 table without lines",page("t2",tt.replace("<table>","<table style='border:0'>").replace("<td>","<td style='border:0;padding:4px 40px'>")),300," ".join(" ".join(r) for r in ROWS))
json.dump(truth,open("truth.json","w",encoding="utf-8"),ensure_ascii=False)
print(len(truth))
