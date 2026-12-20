"""父块自适应截断：_build_evidence 的正文选择逻辑。"""

from types import SimpleNamespace

from app.api.ask import _build_evidence, _prepare_evidence


def _chunk(sub_text: str, parent_text: str, *, chunk_id="c1", page=111, score=0.01) -> SimpleNamespace:
    return SimpleNamespace(
        chunk_id=chunk_id,
        parent_id="p1",
        text=sub_text,
        score=score,
        parent={
            "raw_text": parent_text,
            "doc_id": "doc1", "company": "宁德时代", "section": "资产负债表",
            "unit": "千元", "page_start": page, "page_end": page + 2,
        },
        company="宁德时代", section="资产负债表", section_hint="",
        unit="千元", page_start=page, page_end=page + 2,
        bm25_rank=1, dense_rank=1, top1_score=0.8,
    )


def test_build_evidence_default_uses_parent():
    """focus_terms=None 时退化为旧行为（父块正文），保持向后兼容。"""
    chunk = _chunk("货币资金 333,512,927", "PARENT 货币资金 333,512,927 整表")
    ev = _build_evidence([chunk])[0]
    assert ev.raw_text.startswith("PARENT")


def test_build_evidence_adaptive_sub_with_amount():
    """子块含金额但表头只在父块时，保留父块表头 + 命中子块。"""
    chunk = _chunk("货币资金 333,512,927 303,511,993", "PARENT 整表 单位：千元")
    ev = _build_evidence([chunk], focus_terms=["货币资金"])[0]
    assert ev.raw_text.startswith("PARENT 整表 单位：千元")
    assert "【命中子块】货币资金 333,512,927" in ev.raw_text


def test_build_evidence_adaptive_sub_with_focus_term():
    """子块含焦点词但父块另有表头时，仍保留父块上下文。"""
    chunk = _chunk("流动资产 货币资金 项目", "PARENT 整表 期末余额")
    ev = _build_evidence([chunk], focus_terms=["货币资金"])[0]
    assert ev.raw_text.startswith("PARENT 整表 期末余额")
    assert "【命中子块】流动资产 货币资金 项目" in ev.raw_text


def test_build_evidence_keeps_table_header_for_column_query():
    """表格行子块只带数字时，必须把父块列名一起送进证据，否则模型无法判断口径。"""
    parent = "利润表中归属于母公司的其他综合收益 项目 本期所得税前发生额 6,555,221 1,186,700"
    chunk = _chunk("2.其他权益工具投资公允价值变动\n6,555,221", parent)
    ev = _build_evidence([chunk], focus_terms=["其他权益工具投资公允价值变动"])[0]
    assert "本期所得税前发生额" in ev.raw_text
    assert "6,555,221" in ev.raw_text
    assert "【命中子块】" in ev.raw_text


def test_build_evidence_adaptive_falls_back_to_parent():
    """表头块：子块无金额也不含焦点词 → 回退父块，避免误拒答。"""
    chunk = _chunk("1、合并资产负债表 编制单位 项目 期末余额", "PARENT 货币资金 333,512,927 整表")
    ev = _build_evidence([chunk], focus_terms=["货币资金"])[0]
    assert ev.raw_text.startswith("PARENT")
    assert "333,512,927" in ev.raw_text


def test_build_evidence_metadata_from_parent():
    """元数据（单位/页码/公司）始终来自父块，不受正文截断影响。"""
    chunk = _chunk("货币资金 333,512,927", "PARENT 整表")
    ev = _build_evidence([chunk], focus_terms=["货币资金"])[0]
    assert ev.unit == "千元"
    assert ev.page_start == 111 and ev.page_end == 113
    assert ev.company == "宁德时代"
    assert ev.source_id == "S1"


def test_oci_same_page_two_tables_prefers_named_scope():
    """OCI 同页两张表：题干点名资产负债表口径时不能选利润表行。"""
    parent = (
        "46、其他综合收益 资产负债表中归属于母公司的其他综合收益： 单位：千元 项目 期初金额 本期发生额 "
        "1.权益法下不能转损益的其他综合收益 189,976 128,861 1,359 317,478 "
        "利润表中归属于母公司的其他综合收益： 单位：千元 项目 本期所得税前发生额 "
        "1.权益法下不能转损益的其他综合收益 128,861 128,861"
    )
    balance = _chunk(
        "单位：千元\n1.权益法下不能转损益的其他综合收益 189,976 128,861 1,359 317,478",
        parent, chunk_id="bs", page=193, score=0.01,
    )
    profit = _chunk(
        "单位：千元\n1.权益法下不能转损益的其他综合收益 128,861 128,861",
        parent, chunk_id="pl", page=193, score=0.02,
    )
    evidence, selected = _prepare_evidence(
        [profit, balance],
        focus_terms=["权益法下不能转损益的其他综合收益"],
        primary_focus_terms=["资产负债表口径"],
    )
    assert selected[0].chunk_id == "bs"
    assert "189,976" in evidence[0].raw_text
    assert "【表口径：资产负债表；按表头顺序第一列为期初金额】" in evidence[0].raw_text


def test_oci_section_chunk_kind_and_prefix_via_reference():
    """SEC 节块父块=自身（无双 marker）时，按金额在 OCI 全文中的位置定口径并加前缀。"""
    oci_parent = (
        "46、其他综合收益 资产负债表中归属于母公司的其他综合收益： 单位：千元 项目 期初金额 "
        "一、不能重分类进损益的其他综合收益 722,343 5,323,769 "
        "利润表中归属于母公司的其他综合收益： 单位：千元 项目 本期所得税前发生额 "
        "一、不能重分类进损益的其他综合收益 6,683,792 1,186,700"
    )
    # APP 行子块（P193）：父块是 OCI 全文，提供 reference
    app = _chunk(
        "单位：千元\n2.其他权益工具投资公允价值变动 532,367",
        oci_parent, chunk_id="app", page=193, score=0.01,
    )
    # SEC 利润表节块：父块=自身，首金额 6,683,792 在 OCI 全文 PL marker 之后
    pl_section = _chunk(
        "一、不能重分类进损益的其他综合收益\n6,683,792\n1,186,700\n"
        "2.其他权益工具投资公允价值变动\n6,555,221",
        "一、不能重分类进损益的其他综合收益\n6,683,792\n1,186,700\n"
        "2.其他权益工具投资公允价值变动\n6,555,221",
        chunk_id="pl_section", page=194, score=0.02,
    )
    evidence, selected = _prepare_evidence(
        [app, pl_section],
        focus_terms=["其他权益工具投资公允价值变动", "利润表口径"],
        primary_focus_terms=["其他权益工具投资公允价值变动", "利润表口径"],
    )
    pl = next(item for item in evidence if item.chunk_id == "pl_section")
    assert "【表口径：利润表；按表头顺序第一列为本期所得税前发生额】" in pl.raw_text
    assert "6,683,792" in pl.raw_text and "6,555,221" in pl.raw_text


def test_evidence_dedupes_same_doc_and_page():
    weak = _chunk("表头", "PARENT 表头", chunk_id="weak", score=0.02)
    strong = _chunk("固定资产 146,400,592", "PARENT 固定资产", chunk_id="strong", score=0.01)
    evidence, chunks = _prepare_evidence([weak, strong], focus_terms=["固定资产"])
    assert len(evidence) == 1
    assert chunks[0].chunk_id == "strong"
    assert evidence[0].source_id == "S1"


def test_evidence_budget_truncates_and_renumbers():
    chunks = [
        _chunk("固定资产 146,400,592", "PARENT 固定资产", chunk_id="c1", page=111, score=0.03),
        _chunk("货币资金 12,000", "PARENT 货币资金", chunk_id="c2", page=112, score=0.02),
        _chunk("存货 8,000", "PARENT 存货", chunk_id="c3", page=113, score=0.01),
    ]
    evidence, selected = _prepare_evidence(chunks, focus_terms=["固定资产"], max_tokens=150)
    assert len(evidence) == 2
    assert [item.source_id for item in evidence] == ["S1", "S2"]
    assert [chunk.chunk_id for chunk in selected] == ["c1", "c2"]
