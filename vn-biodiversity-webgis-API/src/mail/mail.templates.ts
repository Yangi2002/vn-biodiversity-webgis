export type MailTemplate =
  | 'verify-email'
  | 'reset-password'
  | 'verified'
  | 'password-changed'
  | 'account-status';
export interface MailPayload {
  url?: string;
  minutes?: number;
  active?: boolean;
}

const escapeHtml = (value: string) =>
  value.replace(
    /[&<>"']/g,
    (c) =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[
        c
      ]!,
  );

export function renderMail(template: MailTemplate, data: MailPayload) {
  const titles: Record<MailTemplate, string> = {
    'verify-email': 'Xác thực địa chỉ email',
    'reset-password': 'Đặt lại mật khẩu',
    verified: 'Xác thực email thành công',
    'password-changed': 'Mật khẩu đã được thay đổi',
    'account-status': 'Trạng thái tài khoản đã thay đổi',
  };
  const title = titles[template];
  const message =
    template === 'verify-email' || template === 'reset-password'
      ? `Liên kết chỉ dùng một lần và hết hạn sau ${data.minutes} phút. Nếu không yêu cầu thao tác này, bạn có thể bỏ qua email.`
      : template === 'verified'
        ? 'Email của bạn đã được xác thực. Bạn có thể đăng nhập vào WebGIS.'
        : template === 'password-changed'
          ? 'Mật khẩu tài khoản vừa được thay đổi. Các phiên đăng nhập đã được thu hồi. Nếu không phải bạn thực hiện, hãy liên hệ quản trị viên.'
          : `Tài khoản của bạn đã ${data.active ? 'được kích hoạt' : 'bị khóa'}. Liên hệ quản trị viên nếu cần hỗ trợ.`;
  const text = `VN Biodiversity WebGIS\n${title}\n\n${message}${data.url ? `\n\n${data.url}` : ''}`;
  const html = `<main style="font-family:Arial,sans-serif;max-width:560px;margin:auto;padding:24px"><p>VN Biodiversity WebGIS</p><h1 style="font-size:22px;color:#18734e">${title}</h1><p>${escapeHtml(message)}</p>${data.url ? `<p><a href="${escapeHtml(data.url)}">${title}</a></p>` : ''}</main>`;
  return { subject: `[WebGIS] ${title}`, text, html };
}
