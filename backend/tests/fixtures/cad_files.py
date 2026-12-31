"""Small, real-format CAD files built in code: no vendor sample is committed.

``solidworks_*`` writes the container SOLIDWORKS 2015+ uses (deflated chunks
under bit-rotated names, XML inside); ``step_file`` writes ISO 10303-21 text.
"""

import struct
import zlib
from xml.sax.saxutils import escape, quoteattr

# The smallest valid PNG: one transparent pixel.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)
_MARKER = b"\x14\x00\x06\x00\x08\x00"


def solidworks_container(streams, bits=3):
    """`bits`: how far this file rotates the bytes of its chunk names."""
    out = b"\x00" * 8 + b"\x01\x02\x03\x04"
    for name, data in streams.items():
        deflate = zlib.compressobj(6, zlib.DEFLATED, -15)
        packed = deflate.compress(data) + deflate.flush()
        raw = bytes(((c >> bits) | (c << (8 - bits))) & 0xFF for c in name.encode())
        out += _MARKER + b"\x00" * 4 + struct.pack("<IIII", zlib.crc32(data), len(packed), len(data), len(raw))
        out += raw + packed
    return out


def _properties(values):
    rows = "".join(f"<property name={quoteattr(k)}><vt>{escape(v)}</vt></property>" for k, v in values.items())
    return f"<Properties>{rows}</Properties>".encode()


def solidworks_part(properties, material="", dimensions=None, configuration="Default", preview=PNG, bits=3, padding=b""):
    dims = "".join(f'<Dimension Name="{k}">{escape(v)}</Dimension>' for k, v in (dimensions or {}).items())
    streams = {
        "swXmlContents/KeyWords": (
            f'<Keywords><Configuration id="0" Name={quoteattr(configuration)} Material={quoteattr(material)}/>'
            f'<Feature Name="Boss-Extrude1" Type="Extrusion">{dims}</Feature></Keywords>'
        ).encode(),
        "docProps/custom.xml": _properties(properties),
    }
    if preview:
        streams["PreviewPNG"] = preview
    return solidworks_container(streams, bits) + padding


def solidworks_assembly(properties, components, preview=PNG, bits=5):
    """`components`: (name, file, quantity), or (..., [children]) for a sub-assembly."""
    files, models = [], []

    def model(file, children):
        at = len(models)
        models.append("")
        files.append(f'<swFile id="F{at}" swPath={quoteattr("C:" + chr(92) + "vault" + chr(92) + file)}/>')
        refs = ""
        for name, child_file, quantity, *grandchildren in children:
            ref = model(child_file, grandchildren[0] if grandchildren else [])
            refs += f'<swReference swModelRef="{ref}" swName={quoteattr(name)}/>' * quantity
        models[at] = f'<swModel id="M{at}" swFileRef="F{at}">{refs}</swModel>'
        return f"M{at}"

    top = model("top.SLDASM", components)
    tree = (f"<tree>{''.join(files)}<swConfiguration swModelRef=\"{top}\" swMostRecentConfiguration=\"YES\"/>"
            f"{''.join(models)}</tree>")
    streams = {
        "swXmlContents/COMPINSTANCETREE": tree.encode(),
        "docProps/custom.xml": _properties(properties),
    }
    if preview:
        streams["PreviewPNG"] = preview
    return solidworks_container(streams, bits)


def step_file(name, components=(), description=""):
    """A STEP assembly: `components` are (product name, quantity). No geometry."""
    rows, at = [], 0

    def add(text):
        nonlocal at
        at += 1
        rows.append(f"#{at}={text};")
        return at

    def product(label, note=""):
        p = add(f"PRODUCT('{label}','{label}','{note}',())")
        f = add(f"PRODUCT_DEFINITION_FORMATION('A','',#{p})")
        return add(f"PRODUCT_DEFINITION('design','',#{f},$)")

    top = product(name, description)
    for label, quantity in components:
        child = product(label)
        for n in range(quantity):
            add(f"NEXT_ASSEMBLY_USAGE_OCCURRENCE('{n}','','',#{top},#{child},$)")
    return (
        "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\n"
        f"FILE_NAME('{name}','2024-01-01',(''),(''),'','','');\nFILE_SCHEMA(('AP242'));\nENDSEC;\nDATA;\n"
        + "\n".join(rows) + "\nENDSEC;\nEND-ISO-10303-21;\n"
    ).encode()


def step_box(name="BOX-1", x=30, y=20, z=10):
    """A STEP part with one solid box, in millimetres."""
    rows = [
        "#1=APPLICATION_CONTEXT('automotive design')",
        "#2=PRODUCT_CONTEXT('',#1,'mechanical')",
        f"#3=PRODUCT('{name}','{name}','',(#2))",
        "#4=PRODUCT_DEFINITION_FORMATION('','',#3)",
        "#5=PRODUCT_DEFINITION_CONTEXT('part definition',#1,'design')",
        "#6=PRODUCT_DEFINITION('design','',#4,#5)",
        "#7=PRODUCT_DEFINITION_SHAPE('','',#6)",
        "#8=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.))",
        "#9=(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))",
        "#10=(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())",
        "#11=UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-6),#8,'','')",
        "#12=(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#11))"
        "GLOBAL_UNIT_ASSIGNED_CONTEXT((#8,#9,#10))REPRESENTATION_CONTEXT('',''))",
    ]
    at = 12

    def add(text):
        nonlocal at
        at += 1
        rows.append(f"#{at}={text}")
        return at

    corners = [(i & 1, i >> 1 & 1, i >> 2 & 1) for i in range(8)]
    points = [add(f"CARTESIAN_POINT('',({a * x:.1f},{b * y:.1f},{c * z:.1f}))") for a, b, c in corners]
    vertices = [add(f"VERTEX_POINT('',#{p})") for p in points]
    edges = {}

    def direction(v):
        return add("DIRECTION('',(" + ",".join(f"{float(i)}" for i in v) + "))")

    def edge(a, b):
        """An oriented edge from corner a to b; each edge curve is shared by two faces."""
        key = (min(a, b), max(a, b))
        if key not in edges:
            unit = [q - p for p, q in zip(corners[key[0]], corners[key[1]])]
            line = add(f"LINE('',#{points[key[0]]},#{add(f'VECTOR({chr(39)}{chr(39)},#{direction(unit)},1.)')})")
            edges[key] = add(f"EDGE_CURVE('',#{vertices[key[0]]},#{vertices[key[1]]},#{line},.T.)")
        return add(f"ORIENTED_EDGE('',*,*,#{edges[key]},{'.T.' if a < b else '.F.'})")

    faces = []
    # Corners counter-clockwise seen from outside, the outward normal, an in-plane axis.
    for loop, normal, axis in (
        ((0, 2, 3, 1), (0, 0, -1), (1, 0, 0)), ((4, 5, 7, 6), (0, 0, 1), (1, 0, 0)),
        ((0, 1, 5, 4), (0, -1, 0), (1, 0, 0)), ((2, 6, 7, 3), (0, 1, 0), (1, 0, 0)),
        ((0, 4, 6, 2), (-1, 0, 0), (0, 1, 0)), ((1, 3, 7, 5), (1, 0, 0), (0, 1, 0)),
    ):
        refs = ",".join(f"#{edge(loop[i], loop[(i + 1) % 4])}" for i in range(4))
        bound = add(f"FACE_OUTER_BOUND('',#{add(f'EDGE_LOOP({chr(39)}{chr(39)},({refs}))')},.T.)")
        place = add(f"AXIS2_PLACEMENT_3D('',#{points[loop[0]]},#{direction(normal)},#{direction(axis)})")
        faces.append(add(f"ADVANCED_FACE('',(#{bound}),#{add(f'PLANE({chr(39)}{chr(39)},#{place})')},.T.)"))
    shell = add("CLOSED_SHELL('',(" + ",".join(f"#{f}" for f in faces) + "))")
    solid = add(f"MANIFOLD_SOLID_BREP('{name}',#{shell})")
    shape = add(f"ADVANCED_BREP_SHAPE_REPRESENTATION('',(#{solid}),#12)")
    add(f"SHAPE_DEFINITION_REPRESENTATION(#7,#{shape})")
    return (
        "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\n"
        f"FILE_NAME('{name}','2024-01-01',(''),(''),'','','');\n"
        "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\nENDSEC;\nDATA;\n"
        + ";\n".join(rows) + ";\nENDSEC;\nEND-ISO-10303-21;\n"
    ).encode()
