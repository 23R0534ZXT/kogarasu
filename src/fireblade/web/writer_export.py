"""Prepare the locally rendered Writer document for a text-only return import."""

from copy import deepcopy
from zipfile import ZipFile

from lxml import etree, html

from fireblade.web.writer_import import OFFICE, STYLE, TEXT


def include_list_styles(source, target, *, markup=None):
    # LibreOffice imports Word numbering as named WWNum styles in styles.xml. A
    # content-only reader can recover the list hierarchy there, but not its numbers.
    # Copy only the referenced list definitions into the *generated* content.xml.
    with ZipFile(source) as package:
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        content = etree.fromstring(package.read("content.xml"), parser)
        all_lists = list(content.iter(TEXT + "list"))
        changed = False
        if markup is not None:
            # Word's multilevel numbering stores one starting number per
            # level, not per independent HTML sublist. Writer has the more
            # precise per-item restart property. Restore each authored start
            # only when its complete list structure survived conversion.
            root = html.fromstring(markup, parser=html.HTMLParser(no_network=True))
            authored = root.xpath("//ol|//ul")
            if len(authored) != len(all_lists):
                raise ValueError("Writer did not preserve the report's list structure.")
            for original, rendered in zip(authored, all_lists, strict=True):
                items = rendered.findall(TEXT + "list-item")
                if len(items) != len(original.findall("li")):
                    raise ValueError("Writer did not preserve the report's list items.")
                if original.tag == "ol" and items:
                    start = original.get("start", "1")
                    if not start.isdecimal() or not 1 <= int(start) <= 9999:
                        raise ValueError("Invalid list start number.")
                    items[0].set(TEXT + "start-value", start)
                    changed = True
        lists = [item for item in all_lists if item.get(TEXT + "style-name")]
        if not lists and not changed:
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
        if not renamed and not changed:
            return False
        with ZipFile(target, "w") as result:
            for item in package.infolist():
                if item.filename == "content.xml":
                    body = etree.tostring(content, encoding="UTF-8", xml_declaration=True)
                else:
                    body = package.read(item)
                result.writestr(item, body)
        return True
