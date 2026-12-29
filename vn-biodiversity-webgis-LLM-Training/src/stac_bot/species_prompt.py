"""Shared labels and instructions for source-grounded species descriptions."""

FIELD_LABELS = {
    'identity': 'Định danh loài',
    'dac_diem_nhan_dang': 'Đặc điểm nhận dạng',
    'sinh_hoc_sinh_thai': 'Sinh cảnh và sinh thái',
}


def render_species_prompt(question, evidence):
    source_lines = [
        f"[{source['number']}] {FIELD_LABELS[source['source_field']]}: {source['content']}"
        for source in evidence
    ]
    return (
        'Chỉ dùng bằng chứng bên dưới. Chép đúng tên khoa học từ mục định danh. '
        'Viết lần lượt: giới thiệu tên loài, đặc điểm nhận dạng, sinh cảnh và sinh thái. '
        'Mỗi mục là một đoạn có câu hoàn chỉnh và số nguồn ở cuối đoạn. '
        'Cách đoạn bằng một dòng trống. Nếu nguồn thiếu thông tin, hãy nói rõ.\n'
        f"Câu hỏi: {question}\nNguồn:\n" + '\n'.join(source_lines) + '\nTrả lời:'
    )
