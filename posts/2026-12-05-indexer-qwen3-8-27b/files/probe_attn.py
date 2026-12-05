# Indexer step 1 (ayourtch, 2026-12-04, "Sure, go ahead!"): how concentrated is Qwen3.8-27B's
# full attention at long context? For sampled query positions in the second half of a long prompt, per full-attention
# layer: the share of attention mass that a SHARED top-K block selection (16-token blocks, all heads share one pick, as in
# MiniMax-M4 MSA2) would keep. Oracle pick = blocks with the most total mass over all heads (an upper bound for any indexer).
# Also a free lookahead proxy: pick by the PREVIOUS full-attention layer's mass (n-4; n-2 is a linear-attention layer here).
# usage: python3 probe_attn.py MODEL_DIR NQ TEXT:CTX:OUT.json [TEXT:CTX:OUT.json ...]   (model loads once; ~36 min from a spinning disk)
import sys,json,math,time,torch,torch.nn.functional as F
from transformers import AutoTokenizer, AutoModelForImageTextToText
from transformers.modeling_utils import ALL_ATTENTION_FUNCTIONS
from transformers.integrations.sdpa_attention import sdpa_attention_forward
mdir,NQ=sys.argv[1],int(sys.argv[2]); JOBS=[(a.split(':')[0],int(a.split(':')[1]),a.split(':')[2]) for a in sys.argv[3:]]
B=16; KS=[32,64,128,256]; LOCAL=4      # K in blocks (512..4096 tokens); first block + LOCAL newest blocks always kept
tok=AutoTokenizer.from_pretrained(mdir)
T=None; qpos=None; prev={}; res={}   # set per job; prev = layer -> block mass [NQ,nblocks] summed over heads (lookahead proxy)
def probe(module,query,key,value,attention_mask,**kw):
    out=sdpa_attention_forward(module,query,key,value,attention_mask,**kw)
    L=module.layer_idx
    if query.shape[2]!=T: return out
    with torch.no_grad():
        H,KV=query.shape[1],key.shape[1]; rep=H//KV
        k=key[0].repeat_interleave(rep,0)                   # [H,T,D] bf16
        nb=math.ceil(T/B); masses=[]
        for i,p in enumerate(qpos.tolist()):
            q=query[0,:,p,:]                                # [H,D]
            lg=torch.einsum('hd,htd->ht',q,k[:,:p+1]).float()*kw.get('scaling',module.scaling)
            w=torch.softmax(lg,-1)                          # [H,p+1]
            pad=nb*B-(p+1); w=F.pad(w,(0,pad)).view(H,nb,B).sum(-1)   # [H,nb] mass per block
            masses.append(w)
        m=torch.stack(masses)                               # [NQ,H,nb]
        tot=m.sum(1)                                        # [NQ,nb] shared score
        r={}
        for K in KS:
            def cover(score):
                s=score.clone()
                for i,p in enumerate(qpos.tolist()):
                    last=p//B; s[i,last+1:]=-1                     # causal: future blocks impossible
                    s[i,0]=1e9; s[i,max(0,last-LOCAL+1):last+1]=1e9 # always-kept blocks
                top=s.topk(K,-1).indices                            # [NQ,K]
                sel=torch.zeros_like(tot,dtype=torch.bool).scatter_(1,top,True)
                c=(m*sel[:,None,:]).sum(-1)                         # [NQ,H] mass kept per head
                return c
            co=cover(tot)
            r[f'oracle_k{K}']={'mean':co.mean().item(),'p10_head_query':co.flatten().quantile(0.10).item(),'min':co.min().item()}
            pl=max([x for x in prev if x<L],default=None)
            if pl is not None:
                cp=cover(prev[pl]); r[f'prevlayer{pl}_k{K}']={'mean':cp.mean().item(),'p10_head_query':cp.flatten().quantile(0.10).item()}
        # how many blocks hold 90% / 95% of a head's mass (per head, no sharing)
        srt=m.sort(-1,descending=True).values.cumsum(-1)
        for t in (0.9,0.95): r[f'blocks_for_{int(t*100)}pct_median']=(srt<t).sum(-1).float().median().item()+1
        prev[L]=tot; res[L]=r
        print(f"L{L:2d} "+" ".join(f"k{K}={r[f'oracle_k{K}']['mean']:.3f}/{r[f'oracle_k{K}']['p10_head_query']:.2f}" for K in KS)
              +(f" prev@k128={r[f'prevlayer{max([x for x in prev if x<L],default=-1)}_k128']['mean']:.3f}" if f"prevlayer{max([x for x in prev if x<L],default=-1)}_k128" in r else "")
              +f" b90={r['blocks_for_90pct_median']:.0f}",flush=True)
    return out
ALL_ATTENTION_FUNCTIONS['probe']=probe
import transformers.modeling_utils as _mu; _mu.caching_allocator_warmup=lambda *a,**k: None  # GB10: cudaMemGetInfo ignores reclaimable page cache
t0=time.time()
model=AutoModelForImageTextToText.from_pretrained(mdir,dtype=torch.bfloat16,device_map='cuda',attn_implementation='sdpa')
for mod in model.modules():
    if hasattr(mod,'config') and getattr(mod.config,'model_type','')=='qwen3_5_text': mod.config._attn_implementation='probe'
model.eval(); print(f"loaded {time.time()-t0:.0f}s T={T} NQ={NQ}",flush=True)
for txtf,ctx,outf in JOBS:
    ids=tok(open(txtf,errors='ignore').read(),return_tensors='pt').input_ids[:,:ctx]
    assert ids.shape[1]==ctx, f"text gives only {ids.shape[1]} tokens"
    T=ctx; qpos=torch.linspace(T//2,T-1,NQ).long(); prev.clear(); res.clear()   # queries sampled in the second half
    print(f"== {txtf} T={T}",flush=True); t0=time.time()
    try:
        with torch.no_grad(): model.model.language_model(input_ids=ids.cuda(),use_cache=False)
    except torch.OutOfMemoryError as e:
        print(f"OOM at T={T}: {str(e)[:120]}",flush=True); torch.cuda.empty_cache(); continue
    print(f"forward {time.time()-t0:.0f}s",flush=True)
    json.dump({'model':mdir,'text':txtf,'ctx':T,'nq':NQ,'block':B,'local':LOCAL,'layers':dict(res)},open(outf,'w'),indent=1)
    torch.cuda.empty_cache()
