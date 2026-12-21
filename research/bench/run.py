import sys,json,re,time,difflib,collections,unicodedata
sys.path.insert(0,sys.argv[1])
from ftc import extract as X
from ftc.common import normalise_for_search as N, ASCII_DIGITS
cfg={"per_file_timeout":600,"ocr":{"languages":"eng+ara","dpi":300,"min_chars":40,"low_confidence":70}}
truth=json.load(open("truth.json",encoding="utf-8"))
clean=lambda t:re.sub(r"[\u200e\u200f\u202a-\u202e]","",t)
toks=lambda t:[w for w in (re.sub(r"^\W+|\W+$","",w) for w in clean(t).split()) if w]
def score(a,b):
    ca,cb=collections.Counter(a),collections.Counter(b); return sum((ca&cb).values())/max(1,len(a))
for k in sorted(truth):
    t0=time.time(); r=X.extract_pdf(k+".pdf",cfg); dt=time.time()-t0
    p=r["pages"][0]; w,g=toks(truth[k]),toks(p["body"])
    nw,ng=[N(x) for x in w],[N(x) for x in g]
    num=[x for x in w if re.fullmatch(r"[\d.,]+",x)]; gn=[x.translate(ASCII_DIGITS) for x in g]
    order=difflib.SequenceMatcher(None,nw,ng,autojunk=False); seq=sum(m.size for m in order.get_matching_blocks())/len(nw)
    print(f"{k:45} exact {score(w,g):4.0%} search {score(nw,ng):4.0%} inorder {seq:4.0%} numbers {score(num,gn):4.0%} of {len(num):2} {p['flags'][0] if p['flags'] else '':18} {dt:5.1f}s",flush=True)
    open(k+".out.txt","w",encoding="utf-8").write(p["body"])
