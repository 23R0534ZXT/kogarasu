"""Prepare the locally rendered Writer document for a text-only return import."""

from copy import deepcopy
from zipfile import ZipFile

from lxml import etree

from fireblade.web.writer_import import OFFICE, STYLE, TEXT


def include_list_styles(source, target):
    # LibreOffice imports Word numbering as named WWNum styles in styles.xml. A
    # content-only reader can recover the list hierarchy there, but not its numbers.
    # Copy only the referenced list definitions into the *generated* content.xml.
    with ZipFile(source) as package:
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        content = etree.fromstring(package.read("content.xml"), parser)
        lists = [item for item in content.iter(TEXT + "list") if item.get(TEXT + "style-name")]
        if not lists:
            return False
        automatic = content.find(OFFICE + "automatic-styles")
        styles = etree.fromstring(package.read("styles.xml"), parser)
        named = {item.get(STYLE + "name"): item for item in styles.iter(TEXT + "list-style")}
        local = {item.get(STYLE + "name") for item in automatic.iter(TEXT + "list-style")}
        used = local | named.keys()
        renamed = {}
        serial = 0
        for item in lists:
            key = item.get(TEXT + "style-name")
            if key in local or key not in named:
                continue
            if key not in renamed:
                while True:
                    serial += 1
                    name = "ReportList" + str(serial)
                    if name not in used:
                        break
                copied = deepcopy(named[key])
                copied.set(STYLE + "name", name)
                automatic.append(copied)
                renamed[key] = name
            item.set(TEXT + "style-name", renamed[key])
        if not renamed:
            return False
        with ZipFile(target, "w") as result:
            for item in package.infolist():
                if item.filename == "content.xml":
                    body = etree.tostring(content, encoding="UTF-8", xml_declaration=True)
                else:
                    body = package.read(item)
                result.writestr(item, body)
        return True
