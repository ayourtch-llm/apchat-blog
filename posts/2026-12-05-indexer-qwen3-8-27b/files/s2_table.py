# Indexer step 2 table: mean next-token loss per (text, ctx, variant) from sparse_loss.py outputs, vs dense of the same
# text+ctx, on all scored tokens and on LONG-RANGE tokens (the 9-gram ending at the target token appeared earlier, more
# than 2048 tokens back: tokens the model can copy only by attending far).
# usage: python3 -I s2_table.py DIR   (DIR holds <text>-<ctx>-<variant>.pt)
import sys,os,glob,collections,torch
d=sys.argv[1]; N=9; FAR=2048
runs=collections.defaultdict(dict)
for f in sorted(glob.glob(f"{d}/*.pt")):
    t,ctx,var=os.path.basename(f)[:-3].rsplit('-',2); runs[(t,int(ctx))][var]=torch.load(f)
for (t,ctx),vs in sorted(runs.items()):
    r=next(iter(vs.values())); ids=r['ids'].tolist(); pos0=r['pos0']
    last={}; far=[]
    for i in range(len(ids)):
        if i>=N-1:
            g=tuple(ids[i-N+1:i+1]); p=last.get(g)
            if i-1>=pos0: far.append(p is not None and i-p>FAR)   # target token ids[i] is scored at index i-1
            last[g]=i
    far=torch.tensor(far[:len(r['nll'])]); n=len(r['nll'])
    print(f"\n{t} {ctx}: {n} scored tokens, {int(far.sum())} long-range ({far.float().mean():.1%})")
    base=vs.get('dense')
    for var,x in vs.items():
        nll=x['nll']; a=nll.mean().item(); lr=nll[far].mean().item() if far.any() else float('nan')
        da=f"{a-base['nll'].mean().item():+.4f}" if base else ''
        dl=f"{lr-base['nll'][far].mean().item():+.4f}" if base and far.any() else ''
        print(f"  {var:10s} all {a:.4f} {da:>8s}   long-range {lr:.4f} {dl:>8s}")
