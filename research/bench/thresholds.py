import sys,json,re,collections,subprocess,zlib,math,os,time
sys.path.insert(0,sys.argv[1]); from pathlib import Path
from ftc.common import normalise_for_search as N
truth=json.load(open("truth.json",encoding="utf-8"))
clean=lambda t:re.sub(r"[‎‏‪-‮]","",t)
toks=lambda t:[N(w) for w in (re.sub(r"^\W+|\W+$","",w) for w in clean(t).split()) if w]
def score(a,b):
    ca,cb=collections.Counter(a),collections.Counter(b); return sum((ca&cb).values())/max(1,len(a))
env=dict(os.environ,OMP_THREAD_LIMIT="1")
def tess(img,*o):
    p=subprocess.run(["tesseract",img,"-","-l","eng+ara","--dpi","300","--psm","3",*o,"tsv"],capture_output=True,env=env)
    rows=[l.split("\t") for l in p.stdout.decode("utf8","replace").splitlines()[1:]]; rows=[r for r in rows if len(r)>11 and r[11].strip() and float(r[10])>=0]
    return [r[11] for r in rows], round(sum(float(r[10]) for r in rows)/len(rows)) if rows else None
def skew(img):
    p=subprocess.run(["tesseract",img,"-","-l","eng+ara","--dpi","300","--psm","2"],capture_output=True,env=env); o=(p.stdout+p.stderr).decode("utf8","replace")
    m=re.search(r"Deskew angle: (-?[\d.]+)",o); r=re.search(r"Orientation: (\d)",o); return (math.degrees(float(m[1])) if m else None, r and r[1])
def turn(pgm,out,deg):
    d=Path(pgm).read_bytes(); m=re.match(rb"P5\s+(\d+)\s+(\d+)\s+\d+\s",d); w,h=int(m[1]),int(m[2]); a=math.radians(deg); c,s=math.cos(a),math.sin(a)
    W,H=w*.24,h*.24; cx,cy=W/2,H/2
    mat=f"{W*c:.4f} {W*s:.4f} {-H*s:.4f} {H*c:.4f} {cx-(W*c-H*s)/2:.4f} {cy-(W*s+H*c)/2:.4f} cm"
    z=zlib.compress(d[m.end():],1); cont=f"q {mat} /I Do Q".encode()
    objs=[b"<</Type/Catalog/Pages 2 0 R>>",b"<</Type/Pages/Kids[3 0 R]/Count 1>>",f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 {W:.2f} {H:.2f}]/Resources<</XObject<</I 5 0 R>>>>/Contents 4 0 R>>".encode(),
     b"<</Length %d>>stream\n%s\nendstream"%(len(cont),cont),f"<</Type/XObject/Subtype/Image/Width {w}/Height {h}/ColorSpace/DeviceGray/BitsPerComponent 8/Filter/FlateDecode/Interpolate true/Length {len(z)}>>stream\n".encode()+z+b"\nendstream"]
    b=b"%PDF-1.4\n"; off=[]
    for i,o in enumerate(objs,1): off.append(len(b)); b+=b"%d 0 obj"%i+o+b"endobj\n"
    x=len(b); b+=b"xref\n0 6\n0000000000 65535 f \n"+b"".join(b"%010d 00000 n \n"%o for o in off)+b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF"%x
    Path(out+".pdf").write_bytes(b); subprocess.run(["pdftoppm","-r","300","-gray","-singlefile",out+".pdf",out],check=True,env=env)
for k in sorted(truth):
    subprocess.run(["pdftoppm","-r","300","-gray","-singlefile",k+".pdf","pg"],check=True)
    t=toks(truth[k]); L=[f"{k:43}"]
    for m in "012":
        t0=time.time(); w,c=tess("pg.pgm","-c","thresholding_method="+m); L.append(f"m{m} {score(t,toks(' '.join(w))):4.0%} {c} n{len(w)} {time.time()-t0:.0f}s")
    t0=time.time(); a,o=skew("pg.pgm"); L.append(f"| skew {a if a is None else round(a,2)} o{o} {time.time()-t0:.1f}s")
    if a and abs(a)>.5:
        for sg in (1,-1):
            turn("pg.pgm","tt",sg*a); w,c=tess("tt.pgm"); L.append(f"rot{sg*a:+.1f} {score(t,toks(' '.join(w))):4.0%} {c}")
    print("  ".join(L),flush=True)
