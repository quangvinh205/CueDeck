"""Present voice checks as short, actionable editor messages."""


def voice_review_result(report):
    rows = []
    limit = report.get('max_speed', 1.5)
    ordered = sorted(report['segments'], key=lambda row: (not bool(row['issues']), row['start']))
    for row in ordered:
        issues = '; '.join(row['issues'])
        if row.get('status') == 'error':
            action = issues + ' · Thử kiểm tra lại; kiểm tra cấu hình giọng nếu vẫn lỗi.'
        elif issues:
            needed = row.get('suggested_speed', 0)
            req_speed = row.get('requested_speed', row.get('speed', 1))
            if report.get('auto_fit') and req_speed > limit:
                action = f"Đã giữ tốc độ riêng {req_speed:.2f}x; câu vẫn chưa khớp · Rút gọn lời hoặc chỉnh thời gian."
            elif row.get('available_duration', 1) <= .02:
                action = 'Câu không còn thời gian trước câu kế tiếp · Sửa mốc bắt đầu/kết thúc.'
            elif needed > limit:
                action = issues + f' · Rút gọn lời hoặc nới thời gian; cần khoảng {needed:.2f}x, vượt giới hạn {limit:.2f}x.'
            elif needed:
                action = issues + f' · Bật tự khớp hoặc nghe thử ở khoảng {needed:.2f}x.'
            else:
                action = issues + ' · Kiểm tra lại mốc thời gian.'
        else:
            req_speed = row.get('requested_speed', row.get('speed', 1))
            action = f"Hợp lệ · tự chỉnh từ {req_speed:.2f}x" if row.get('auto_fitted') else 'Hợp lệ'
        if row.get('schedule_shift_seconds'):
            action += f" · Dời audio {row['schedule_shift_seconds']:.2f}s để tránh chồng tiếng, giữ mốc phụ đề"
        if row.get('borrowed_slack_seconds'):
            action += f" · Dùng thêm {row['borrowed_slack_seconds']:.2f}s từ khoảng dư kế tiếp"
        ids = row.get('cue_ids', [row['id']])
        if len(ids) > 1:
            action += ' · Đọc chung các câu ' + ', '.join(map(str, ids))
        rows.append([row['id'], row['start'], row['end'], row['text'],
                     round(row.get('duration', 0), 2), round(row.get('available_duration', row['end'] - row['start']), 2),
                     round(row.get('speed', 1), 3), action])
    bad = sum(bool(row['issues']) for row in report['segments'])
    adjusted = sum(bool(row.get('auto_fitted')) for row in report['segments'])
    total = sum(len(row.get('cue_ids', [row['id']])) for row in report['segments'])
    message = f'Đã kiểm tra {total} câu. '
    if adjusted:
        message += f'Đã tự khớp tốc độ {adjusted} nhóm câu. '
    if report.get('failed_fast'):
        message += 'Đã dừng sớm vì dịch vụ giọng đọc không trả audio. Chọn giọng khác hoặc thử lại sau; các câu còn lại chưa được kiểm tra.'
    elif bad:
        message += f'Còn {bad} nhóm cần sửa, được đưa lên đầu bảng. Bấm vào dòng để mở câu; rút gọn hoặc chỉnh thời gian rồi kiểm tra lại.'
    else:
        message += 'Giọng đọc đã khớp thời gian. Có thể xuất video kèm tiếng Việt.'
    return rows, message
