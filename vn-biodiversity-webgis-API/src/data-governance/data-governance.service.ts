import { BadRequestException, Injectable } from '@nestjs/common';
import { isEditorSourceTable } from '../editor/editor.types';
import { DataGovernanceRepository } from './data-governance.repository';

@Injectable()
export class DataGovernanceService {
  constructor(private readonly repository: DataGovernanceRepository) {}

  list(status = 'pending', sourceTable = '', page = '1') {
    if (!['pending', 'approved', 'rejected'].includes(status) ||
        (sourceTable && !isEditorSourceTable(sourceTable)) ||
        !/^\d{1,6}$/.test(page) || +page < 1) {
      throw new BadRequestException('Bộ lọc yêu cầu không hợp lệ.');
    }
    return this.repository.list(status, sourceTable, +page);
  }

  review(reviewer: string, body: unknown) {
    const { ids, decision, note = '' } = (body ?? {}) as Record<string, unknown>;
    if (!Array.isArray(ids) || !ids.length || ids.length > 100 ||
        !ids.every(id => typeof id === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)) ||
        new Set(ids.map(id => id.toLowerCase())).size !== ids.length) {
      throw new BadRequestException('Chọn từ 1 đến 100 yêu cầu khác nhau.');
    }
    if (decision !== 'approved' && decision !== 'rejected') {
      throw new BadRequestException('Quyết định duyệt không hợp lệ.');
    }
    if (typeof note !== 'string' || note.length > 2000 || (decision === 'rejected' && !note.trim())) {
      throw new BadRequestException('Nhập lý do từ chối và giới hạn ghi chú trong 2.000 ký tự.');
    }
    return this.repository.review(reviewer, ids, decision, note.trim());
  }
}
