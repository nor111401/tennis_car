# -*- coding: utf-8 -*-
import sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

try:
    from pypdf import PdfReader
except Exception:
    from PyPDF2 import PdfReader

files = [
    r'规格书/GC-P2304-GS-2基站规格书.pdf',
    r'规格书/MK8000STR3.9-GC标签规格书.pdf',
]
keys = ['模式', 'ROLE', 'MODE', 'role', 'mode']

for f in files:
    print('\n' + '=' * 50)
    print(f)
    print('=' * 50)
    r = PdfReader(f)
    for i, p in enumerate(r.pages):
        t = p.extract_text() or ''
        for line in t.split('\n'):
            if any(k in line for k in keys):
                print('[p%d] %s' % (i + 1, line.strip()))
