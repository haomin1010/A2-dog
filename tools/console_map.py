"""Prepare local display-only XY samples from a verified binary XYZ PCD.
No robot or web connection. Raw clouds and derivatives stay outside git.
"""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np


def layer(pcd, output):
    content = Path(pcd).read_bytes()
    header, sep, raw = content.partition(b"DATA binary\n")
    if not sep:
        header, sep, raw = content.partition(b"DATA binary\r\n")
    if not sep or len(header)>8192:
        raise ValueError("只支持 binary XYZ PCD")
    fields = {}
    for line in header.decode("ascii").splitlines():
        if line and not line.startswith("#"):
            key, *v = line.split()
            fields[key] = v
    if (fields["FIELDS"] != ['x','y','z'] or fields["TYPE"] != ['F']*3
            or fields["SIZE"] != ['4']*3 or fields.get('COUNT',['1']*3) != ['1']*3
            or len(raw) != 12*int(fields['POINTS'][0])):
        raise ValueError("仅支持三个 float32 坐标，点数需匹配")
    xyz = np.frombuffer(raw, dtype='<f4').reshape((-1,3))
    clean = xyz[np.isfinite(xyz).all(axis=1)]
    # Visual cross section only. Do not infer traversable cells from this layer.
    xy = clean[(clean[:,2] > -.2) & (clean[:,2] < 1.6),:2]
    xy = np.unique(np.rint(xy/.04),axis=0)
    if len(xy)>40000:
        xy=xy[np.linspace(0,len(xy)-1,40000,dtype=int)]
    points = [[round(x*.04,2),round(y*.04,2)] for x,y in xy]
    digest = hashlib.sha256(content).hexdigest()
    output.mkdir(parents=True,exist_ok=True)
    target = output/(digest+'.json')
    target.write_text(json.dumps(dict(cloud=digest,points=points),separators=(',',':')),encoding="utf-8")
    return digest, len(points)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pcd', type=Path)
    parser.add_argument('--output',type=Path,default=Path('data/console'))
    args = parser.parse_args()
    print(*layer(args.pcd,args.output))
