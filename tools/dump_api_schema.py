"""
IL2CPP v39 Metadata Dumper for AnaDosR (Another Eidos of Dragon Vein R).
Extracts all Api*, ApiResponse*, and related data model classes and their fields/methods
from D:\Games\AnaDos\anados_Data\il2cpp_data\Metadata\global-metadata.dat.
"""
import json
import os
import struct

META_PATH = r"D:\Games\AnaDos\anados_Data\il2cpp_data\Metadata\global-metadata.dat"
OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    data = open(META_PATH, "rb").read()
    magic, version = struct.unpack_from("<II", data, 0)
    assert magic == 0xFAB11BAF and version == 39, f"Unexpected metadata {hex(magic)} v{version}"

    str_off = struct.unpack_from("<I", data, 0x20)[0]
    m_off, _, _ = struct.unpack_from("<3I", data, 0x044)
    f_off, _, _ = struct.unpack_from("<3I", data, 0x08C)
    nt_off, _, _ = struct.unpack_from("<3I", data, 0x0BC)
    td_off, _, td_cnt = struct.unpack_from("<3I", data, 0x0EC)

    def get_str(idx: int) -> str:
        if idx >= len(data) - str_off:
            return ""
        end = data.find(b"\x00", str_off + idx)
        if end == -1:
            return ""
        return data[str_off + idx : end].decode("utf-8", "ignore")

    # Parse all types in Assembly-CSharp.dll (Image 0: first 6687 types)
    types = []
    for i in range(6687):
        rec = struct.unpack_from("<13I10HI", data, td_off + i * 76)
        name = get_str(rec[0])
        ns = get_str(rec[1])
        f_start = rec[5]
        m_start = rec[6]
        nt_start = rec[9]
        m_cnt, p_cnt, f_cnt, e_cnt, nt_cnt = rec[13:18]

        fields = []
        if f_start != 0xFFFFFFFF and f_cnt < 500:
            for fi in range(f_start, f_start + f_cnt):
                fname_idx, ftype_idx, ftoken = struct.unpack_from("<IIH", data, f_off + fi * 10)
                fields.append(get_str(fname_idx))

        methods = []
        if m_start != 0xFFFFFFFF and m_cnt < 500:
            for mi in range(m_start, m_start + m_cnt):
                mname_idx = struct.unpack_from("<I", data, m_off + mi * 30)[0]
                methods.append(get_str(mname_idx))

        nested = []
        if nt_start != 0xFFFFFFFF and nt_cnt < 100:
            for ni in range(nt_start, nt_start + nt_cnt):
                nested_idx = struct.unpack_from("<I", data, nt_off + ni * 4)[0]
                nested.append(nested_idx)

        types.append({
            "index": i,
            "namespace": ns,
            "name": name,
            "fields": fields,
            "methods": methods,
            "nested": nested,
        })

    # Map parent relationships for nested types
    parent_map = {}
    for t in types:
        for ni in t["nested"]:
            parent_map[ni] = t["name"]

    # Collect API-related types
    api_types = []
    for t in types:
        pname = parent_map.get(t["index"], "")
        full_name = f"{pname}.{t['name']}" if pname else t["name"]
        if (
            t["name"].startswith("Api")
            or pname.startswith("Api")
            or t["name"].endswith("Data")
            or "Response" in t["name"]
            or "SendParam" in t["name"]
            or "Master" in t["name"]
        ):
            t["full_name"] = full_name
            api_types.append(t)

    # Save concise readable dump of all Api* and ApiResponse* types
    api_only = [
        t for t in api_types
        if t["full_name"].startswith("Api")
        and not t["name"].startswith("<>")
        and not t["name"].startswith("<")
    ]
    out_txt = os.path.join(OUT_DIR, "api_schema_dump.txt")
    with open(out_txt, "w", encoding="utf-8") as f:
        for t in api_only:
            f.write(f"=== {t['full_name']} (idx={t['index']}) ===\n")
            if t["fields"]:
                f.write("  fields:  " + ", ".join(t["fields"]) + "\n")
            if t["methods"]:
                f.write("  methods: " + ", ".join(t["methods"]) + "\n")
            if t["nested"]:
                nested_names = [types[ni]["name"] for ni in t["nested"] if ni < len(types)]
                f.write("  nested:  " + ", ".join(nested_names) + "\n")

    out_json = os.path.join(OUT_DIR, "all_assembly_csharp_types.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(types, f, ensure_ascii=False, indent=2)

    print(f"Dumped {len(api_only)} Api* types to {out_txt}")
    print(f"Dumped {len(types)} total Assembly-CSharp types to {out_json}")


if __name__ == "__main__":
    main()
