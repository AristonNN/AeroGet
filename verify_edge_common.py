"""Exercise vanilla verify_edge.py's default-off case with actual ZIP/PDF fixtures.
The original script and extension are read only. Only disposable app and Edge data are used.
"""
import argparse, hashlib, io, zipfile
from pathlib import Path

def fixtures():
    member = b"AeroGet legitimate loopback ZIP member.\n" * 46000
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(zipfile.ZipInfo("fixture.txt",(2026,1,1,0,0,0)), member)
    zipdata = z.getvalue()
    assert zipfile.is_zipfile(io.BytesIO(zipdata))
    with zipfile.ZipFile(io.BytesIO(zipdata)) as archive:
        assert archive.testzip() is None and archive.read("fixture.txt")==member
    f = bytearray(b"%PDF-1.4\n")
    st = b"BT /F1 14 Tf 35 70 Td (AeroGet one-page loopback PDF fixture) Tj ET\n"
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 360 100] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
            b"<< /Length " + str(len(st)).encode()+b" >>\nstream\n"+st+b"endstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    offsets = []
    for i,obj in enumerate(objs,1):
        offsets.append(len(f))
        f.extend(str(i).encode()+b" 0 obj\n"+obj+b"\nendobj\n")
    f.extend(b"% harmless padding to exercise ordinary attachment flow\n"*32000)
    xref=len(f)
    f.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for at in offsets:
        f.extend(f"{at:010d} 00000 n \n".encode())
    f.extend(b"trailer\n<< /Root 1 0 R /Size 6 >>\nstartxref\n"+str(xref).encode()+b"\n%%EOF\n")
    assert f[xref:xref+4]==b"xref" and (b"/Count 1" in f)
    return {"zip":zipdata,"pdf":bytes(f)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind",choices=("control","zip","pdf"))
    args=parser.parse_args()
    p=Path(__file__).resolve().with_name("verify_edge.py")
    source=p.read_text(encoding="utf-8-sig")
    def replace_checked(before,after):
        nonlocal source
        if source.count(before)!=1:
            raise RuntimeError("Unexpected original test structure; refusing to run modified test: "+before)
        source=source.replace(before,after,1)
    replace_checked("            download(2)\n            configure(", "            download(2)\n            return\n            configure(")
    replace_checked('["file0.agt7", "file1.agt7", "file10.agt7", "file11.agt7", "file12.agt7"]','["file0.agt7"]')
    baseline=bytes(range(256))*16384
    if args.kind!="control":
        mime={"zip":"application/zip","pdf":"application/pdf"}[args.kind]
        baseline=fixtures()[args.kind]
        replace_checked("DATA = bytes(range(256)) * 16384","DATA = FIXTURE")
        line='        self.send_header("Content-Type", "application/x-aeroget-test")'
        replace_checked(line,'        self.send_header("Content-Type", "'+mime+'")\n'
          +'        self.send_header("Content-Disposition", "attachment; filename="+self.path.rsplit("/",1)[-1])')
        source=source.replace(".agt7","."+args.kind)
    print("ORIGINAL HARNESS DEFAULT-OFF",args.kind,len(baseline),hashlib.sha256(baseline).hexdigest(),flush=True)
    ns={"__name__":"aeroget_fixture","__file__":str(p),"FIXTURE":baseline}
    exec(compile(source,str(p), "exec"),ns)
    ns["run"]()
    print("ORIGINAL HARNESS NATIVE PASS",args.kind,flush=True)

if __name__=="__main__":
    main()

