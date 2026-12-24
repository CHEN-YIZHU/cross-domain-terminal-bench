"""Embed Adobe's licensed Unicode CMap for searchable Fandol CID fonts."""
from pathlib import Path
import sys
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, DecodedStreamObject

pdf=Path(sys.argv[1])
cmap=Path(sys.argv[2]) if len(sys.argv)>2 else Path(__file__).resolve().parents[1]/'report/Adobe-GB1-UCS2'
reader=PdfReader(pdf)
writer=PdfWriter()
writer.clone_document_from_reader(reader)
stream=DecodedStreamObject()
stream.set_data(cmap.read_bytes())
ref=writer._add_object(stream.flate_encode())
n=0
seen=set()
for page in writer.pages:
    for value in page['/Resources']['/Font'].values():
        font=value.get_object()
        if id(font) in seen or '/ToUnicode' in font:
            continue
        seen.add(id(font))
        if font.get('/Encoding')!='/Identity-H' or '/DescendantFonts' not in font:
            continue
        info=font['/DescendantFonts'][0].get_object().get('/CIDSystemInfo',{})
        if info.get('/Registry')=='Adobe' and info.get('/Ordering')=='GB1':
            font[NameObject('/ToUnicode')]=ref
            n+=1
output=pdf.with_suffix('.unicode.pdf')
with output.open('wb') as handle:
    writer.write(handle)
s=''.join(p.extract_text() for p in PdfReader(output).pages)
assert '跨领域 Terminal-Bench' in s and '非专长' in s and 'deepseek-v4.1-flash-1017' in s
output.replace(pdf)
print('Verified searchable Chinese report',len(reader.pages),'pages',n,'font mappings')
