"""Recognize documented tool metadata only before a matching CSV header."""

import csv
import io

HEADERS = {
    "pescan - ": "compiled,time-UTC,created,time-UTC,access,time-UTC,modify,time-UTC,size,type,cpu,linker,code size,init data,uninit data,image ver,subsys ver,min OS,entry rva,entryfaddr,imagebase,cert,chksum,md5,company,file,rating,notes,PEiD,symbol file",
    "wisp - ": "mft entry,mft seq,parent mft,seqnum,type,file mdate,time-UTC,file adate,time-UTC,mftdate,time-UTC,file cdate,time-UTC,dir/file,size resv,size used,flags,name,slack comment",
}


def preamble_lines(stream):
    first = stream.readline(65536)
    if not first.endswith(("\n", "\r")):
        return 0
    if first.startswith("#TYPE "):
        # Export-Csv emits a standalone type name, not a delimited record.
        # A real column called "#TYPE Category" must not consume the header
        # (and thereby turn the first evidence row into column names).
        type_name = first.removeprefix("#TYPE ").rstrip("\r\n")
        if not type_name.strip() or any(sep in type_name for sep in ',;\t|"'):
            return 0
        if "." in type_name and not any(char.isspace() for char in type_name):
            return 1
        # A bare custom type and an ordinary one-column heading can look
        # identical. Only discard it when the following CSV header has
        # multiple fields; punctuation inside a quoted value is still data.
        sample = stream.read(65536).lstrip("\r\n")
        for delimiter in (",", ";", "\t", "|"):
            try:
                fields = next(
                    csv.reader(io.StringIO(sample, newline=""), delimiter=delimiter, strict=True)
                )
            except (csv.Error, StopIteration):
                continue
            if len(fields) > 1:
                return 1
        return 0
    for prefix, header in HEADERS.items():
        if first.startswith(prefix):
            lines = [stream.readline(65536) for _ in range(4)]
            if any(not line.endswith(("\n", "\r")) for line in lines[:3]):
                return 0
            try:
                actual = next(csv.reader([lines[-1]], strict=True))
            except (csv.Error, StopIteration):
                return 0
            if [x.strip().casefold() for x in actual] == header.casefold().split(","):
                return 4
    return 0
