# Indexer steps 2 and 3 (ayourtch, 2026-12-04, "Yeah try step2 !"): does the attention mass lost by a shared
# top-K block pick (step 1: ~25% at 128K) hurt OUTPUT? Run Qwen3.8-27B with block-sparse attention on its 16 full-attention
# layers and compare per-token next-token loss against dense, on the second half of a long prompt.
# Pick per query, shared by all heads (MiniMax-M4 MSA2 style), 16-token blocks, first block + LOCAL newest always kept:
#   oracle = blocks with the most dense attention mass in THIS layer (upper bound for any indexer)
#   prev   = blocks with the most mass in the PREVIOUS full-attention layer (free lookahead proxy)
#            NOTE (step 3): optimistic -- that mass is from the previous layer's FULL attention, which a sparse server never computes
#   chain  = realistic version of prev: the previous layer's mass from its SPARSE (picked-only) attention; the first
#            full-attention layer runs dense (it has no earlier layer to pick for it)
#   quest  = score each block by softmax(q . mean key of the block), summed over heads (Quest-style block summary, ~1/B the cost)
# Variant "full" = the same chunked code path with every block kept: must reproduce dense (positive control on the code).
# usage: python3 sparse_loss.py MODEL_DIR OUTDIR TEXT:CTX:VARIANT[,VARIANT...] ...   VARIANT = dense|full|oracleK|prevK|chainK|questK (K in blocks)
# writes OUTDIR/<text>-<ctx>-<variant>.pt = {'ids': prompt ids, 'pos0': first scored position, 'nll': fp32 [n]}
import sys,os,math,time,torch,torch.nn.functional as F
from transformers import AutoTokenizer, AutoModelForImageTextToText
from transformers.modeling_utils import ALL_ATTENTION_FUNCTIONS
from transformers.integrations.sdpa_attention import sdpa_attention_forward
mdir,outdir=sys.argv[1],sys.argv[2]; os.makedirs(outdir,exist_ok=True)
JOBS=[(a.split(':')[0],int(a.split(':')[1]),a.split(':')[2].split(',')) for a in sys.argv[3:]]
B=16; LOCAL=4; QC=int(os.environ.get('QC','256')); CH=int(os.environ.get('CH','0'))  # CH>0: prefill in CH-token chunks        # block size, always-kept newest blocks, query chunk
MODE=None; K=None; prevtot={}  # prevtot: layer -> [T,nb] bf16 head-summed block mass (for the next layer's 'prev' pick)

def sparse(module,query,key,value,attention_mask,**kw):
    if MODE=='dense': return sdpa_attention_forward(module,query,key,value,attention_mask,**kw)
    # NOTE chunked prefill (CH>0): sdpa 'dense' is WRONG there (2.68 vs 1.23 at 8K: causal mask misaligned when q_len<k_len);
    # the main loop refuses dense with CH>0 -- use 'full' (this code, nothing dropped) as the baseline instead.
    L=module.layer_idx; sc=kw.get('scaling') or module.scaling
    _,H,T,D=query.shape; rep=H//key.shape[1]; Tk=key.shape[2]; off=Tk-T          # off>0 when prefilling in chunks with a cache
    k=key[0].repeat_interleave(rep,0); v=value[0].repeat_interleave(rep,0); q=query[0]   # [H,T,D]
    nb=math.ceil(Tk/B); out=torch.empty(T,H,v.shape[-1],dtype=query.dtype,device=query.device)
    mytot=torch.empty(T,nb,dtype=torch.bfloat16,device=query.device)
    pl=max([x for x in prevtot if x<L],default=None)
    for c0 in range(0,T,QC):
        c1=min(T,c0+QC); n=c1-c0; a1=off+c1; nbc=math.ceil(a1/B)            # a1 = absolute end (keys 0..a1-1 visible)
        lg=torch.einsum('hqd,htd->hqt',q[:,c0:c1],k[:,:a1]).float()*sc          # [H,n,a1]
        qp=torch.arange(off+c0,a1,device=lg.device)                             # absolute query positions
        fut=torch.arange(a1,device=lg.device)[None,:]>qp[:,None]                # [n,a1] causal
        lg.masked_fill_(fut[None],float('-inf'))
        w=torch.softmax(lg,-1)
        bm=F.pad(w,(0,nbc*B-a1)).view(H,n,nbc,B).sum(-1).sum(0)                 # [n,nbc] head-summed block mass
        mytot[c0:c1].zero_(); mytot[c0:c1,:nbc]=bm.bfloat16()
        if MODE!='full':
            if MODE=='quest':
                kp=F.pad(k[:,:a1],(0,0,0,nbc*B-a1)).view(H,nbc,B,-1).float().sum(2)
                cnt=torch.full((nbc,),float(B),device=lg.device); cnt[-1]=a1-(nbc-1)*B; kb=kp/cnt[None,:,None]   # mean key per block
                bl=torch.einsum('hqd,hbd->hqb',q[:,c0:c1].float(),kb)*sc
                bl.masked_fill_((torch.arange(nbc,device=lg.device)[None,:]*B>qp[:,None])[None],float('-inf'))
                score=torch.softmax(bl,-1).sum(0)
            elif MODE=='chain' and pl is None: score=None                            # first full-attention layer: dense
            else: score=(bm if MODE=='oracle' else prevtot[pl][c0:c1,:nbc].float()) if (MODE=='oracle' or pl is not None) else bm
        if MODE!='full' and score is not None:
            score=score.clone(); last=qp//B; bi=torch.arange(nbc,device=lg.device)[None,:]
            score[bi>last[:,None]]=-1                                           # future blocks
            score[:,0]=1e9; score[(bi<=last[:,None])&(bi>last[:,None]-LOCAL)]=1e9  # first + LOCAL newest
            kk=min(K,nbc); top=score.topk(kk,-1).indices
            sel=torch.zeros(n,nbc,dtype=torch.bool,device=lg.device).scatter_(1,top,True)
            sel&=~(bi>last[:,None])
            keep=sel.repeat_interleave(B,1)[:,:a1]                              # [n,c1]
            lg.masked_fill_(~keep[None],float('-inf')); w=torch.softmax(lg,-1)
            if MODE=='chain': mytot[c0:c1,:nbc]=F.pad(w,(0,nbc*B-a1)).view(H,n,nbc,B).sum(-1).sum(0).bfloat16()  # mass a sparse layer really sees
        out[c0:c1]=torch.einsum('hqt,htd->qhd',w.to(v.dtype),v[:,:a1])
        del lg,w
    prevtot.clear(); prevtot[L]=mytot                                           # keep only the newest layer
    return out[None],None
ALL_ATTENTION_FUNCTIONS['sparse']=sparse
import transformers.modeling_utils as _mu; _mu.caching_allocator_warmup=lambda *a,**k: None  # GB10: page cache counts as used
tok=AutoTokenizer.from_pretrained(mdir); t0=time.time()
model=AutoModelForImageTextToText.from_pretrained(mdir,dtype=torch.bfloat16,device_map='cuda',attn_implementation='sdpa')
for mod in model.modules():
    if hasattr(mod,'config') and getattr(mod.config,'model_type','')=='qwen3_5_text': mod.config._attn_implementation='sparse'
model.eval(); print(f"loaded {time.time()-t0:.0f}s",flush=True)
for txtf,ctx,variants in JOBS:
    ids=tok(open(txtf,errors='ignore').read(),return_tensors='pt').input_ids[:,:ctx]
    assert ids.shape[1]==ctx, f"text gives only {ids.shape[1]} tokens"
    pos0=ctx//2
    for var in variants:
        MODE=''.join(c for c in var if c.isalpha()); K=int(''.join(c for c in var if c.isdigit()) or 0); prevtot.clear()
        assert not (CH and MODE=='dense'), "dense+CH is wrong (sdpa mask misaligned); use 'full' as the baseline"
        assert MODE in ('dense','full','oracle','prev','chain','quest') and (K>0 or MODE in ('dense','full')), f"bad variant {var!r}"
        outf=f"{outdir}/{os.path.basename(txtf).split('.')[0]}-{ctx}-{var}.pt"
        if os.path.exists(outf): print(f"skip {outf}",flush=True); continue
        t0=time.time()
        try:
            with torch.no_grad():
                if CH==0: h=model.model.language_model(input_ids=ids.cuda(),use_cache=False).last_hidden_state[0]
                else:     # chunked prefill with the model's own cache: needed at 256K (one pass was SIGKILLed, 119 GB unified)
                    pkv=None; hs=[]
                    for s0 in range(0,ctx,CH):
                        o=model.model.language_model(input_ids=ids[:,s0:s0+CH].cuda(),past_key_values=pkv,use_cache=True)
                        pkv=o.past_key_values; hs.append(o.last_hidden_state[0] if s0+CH>pos0 else None); prevtot.clear()
                    h=torch.cat([x if x is not None else torch.empty(0,device='cuda',dtype=torch.bfloat16).new_zeros(CH,hs[-1].shape[-1]) for x in hs]); del pkv,hs
                nll=[]
                for s in range(pos0,ctx-1,2048):
                    e=min(ctx-1,s+2048); lo=model.lm_head(h[s:e]).float()
                    nll.append(F.cross_entropy(lo,ids[0,s+1:e+1].cuda(),reduction='none').cpu())
                nll=torch.cat(nll)
        except torch.OutOfMemoryError as ex:
            print(f"OOM {var} T={ctx}: {str(ex)[:120]}",flush=True); torch.cuda.empty_cache(); continue
        torch.save({'ids':ids[0],'pos0':pos0,'nll':nll},outf); prevtot.clear(); del h; torch.cuda.empty_cache()
        print(f"{txtf} T={ctx} {var}: mean nll {nll.mean():.4f} over {len(nll)} tokens, {time.time()-t0:.0f}s",flush=True)
print("ALL-DONE",flush=True)
