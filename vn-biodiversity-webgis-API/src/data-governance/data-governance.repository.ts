import { ConflictException, Injectable } from '@nestjs/common';
import { Prisma } from '@prisma/client';
import { catalogPublished } from '../common/utils/catalog-revision';
import { isEditorSourceTable, type EditorChangeRequest, type EditorSpeciesDraft } from '../editor/editor.types';
import { PrismaService } from '../prisma/prisma.service';

const columns = {
  vietnameseName: 'ten_viet_nam',
  scientificName: 'ten_latin',
  className: 'lop_nhom',
  order: 'bo',
  family: 'ho',
  identification: 'dac_diem_nhan_dang',
  ecology: 'sinh_hoc_sinh_thai',
  distribution: 'phan_bo',
  conservationStatus: 'tinh_trang',
  protectionMeasures: 'bien_phap_bao_ve',
  description: 'mo_ta',
  references: 'tai_lieu_dan',
} as const;

@Injectable()
export class DataGovernanceRepository {
  constructor(private readonly prisma: PrismaService) {}

  async list(status: string, sourceTable: string, page: number) {
    const rows = await this.prisma.$queryRaw<EditorChangeRequest[]>`
      SELECT r.*, submitter.email AS submitter, reviewer.email AS reviewer
      FROM species_change_requests r
      JOIN app_users submitter ON submitter.user_id = r.submitted_by
      LEFT JOIN app_users reviewer ON reviewer.user_id = r.reviewed_by
      WHERE r.status = ${status} AND (${sourceTable} = '' OR r.source_table = ${sourceTable})
      ORDER BY r.submitted_at DESC, r.request_id
      LIMIT 51 OFFSET ${(page - 1) * 50}
    `;
    return { items: rows.slice(0, 50), hasNext: rows.length > 50 };
  }

  async review(reviewer: string, ids: string[], decision: 'approved' | 'rejected', note: string) {
    const result = await this.prisma.$transaction(async tx => {
      const requests = await tx.$queryRaw<EditorChangeRequest[]>`
        SELECT * FROM species_change_requests
        WHERE request_id = ANY(${ids}::uuid[]) AND status = 'pending'
        ORDER BY source_table, species_id, request_id FOR UPDATE
      `;
      if (requests.length !== ids.length) {
        throw new ConflictException('Một số yêu cầu đã được xử lý hoặc không tồn tại. Hãy tải lại danh sách.');
      }
      if (decision === 'approved') {
        const tables = new Set(requests.map(row => row.source_table));
        for (const table of tables) {
          if (!isEditorSourceTable(table)) throw new ConflictException('Bảng loài không hợp lệ.');
          // Serialize writers per source, including imports that bypass this service.
          await tx.$executeRaw`LOCK TABLE ${Prisma.raw(table)} IN SHARE ROW EXCLUSIVE MODE`;
        }
        const targets = new Set<string>();
        for (const request of requests) {
          const target = request.source_table + ':' + request.species_id;
          if (targets.has(target)) throw new ConflictException('Một nhóm chỉ được chứa một đề xuất cho mỗi hồ sơ.');
          targets.add(target);
          await this.publish(tx, request);
        }
      }
      const count = await tx.$executeRaw`
        UPDATE species_change_requests
        SET status = ${decision}, reviewed_by = ${reviewer}::uuid, reviewed_at = clock_timestamp(), review_note = ${note || null}
        WHERE request_id = ANY(${ids}::uuid[]) AND status = 'pending'
      `;
      return { count, decision };
    }, { timeout: 30000 });
    if (decision === 'approved') catalogPublished();
    return result;
  }

  private async publish(tx: Prisma.TransactionClient, request: EditorChangeRequest) {
    const { source_table, species_id, payload, action_type } = request;
    const conflict = new ConflictException(`Hồ sơ ${species_id} đã thay đổi, bị trùng hoặc có dữ liệu không hợp lệ.`);
    if (!isEditorSourceTable(source_table) || payload?.sourceTable !== source_table ||
        payload.speciesId !== species_id || !species_id.trim() || species_id.length > 120 ||
        typeof payload.scientificName !== 'string' || !payload.scientificName.trim() ||
        payload.scientificName.length > 500 || !['create', 'import', 'update'].includes(action_type)) {
      throw conflict;
    }
    const table = Prisma.raw(source_table);
    const [state] = await tx.$queryRaw<{ present: boolean; duplicate: boolean; stale: boolean }[]>`
      SELECT EXISTS (SELECT 1 FROM ${table} WHERE species_id = ${species_id}) AS present,
        EXISTS (SELECT 1 FROM ${table} WHERE species_id <> ${species_id} AND (
          lower(trim(species_id)) = lower(trim(${species_id})) OR
          lower(regexp_replace(trim(ten_latin), '\\s+', ' ', 'g')) =
          lower(regexp_replace(trim(${payload.scientificName}), '\\s+', ' ', 'g'))
        )) AS duplicate,
        EXISTS (SELECT 1 FROM species_change_requests
          WHERE source_table = ${source_table} AND species_id = ${species_id}
            AND status = 'approved' AND reviewed_at >= ${request.submitted_at}) AS stale
    `;
    if (state.duplicate || state.stale || state.present !== (action_type === 'update')) throw conflict;
    const fields = Object.entries(columns).flatMap(([key, column]) => {
      const value = payload[key as keyof EditorSpeciesDraft];
      if (value === undefined) return [];
      if (typeof value !== 'string' || value.length > 20000) throw conflict;
      return [{ column: Prisma.raw(column), value: value.trim() || null }];
    });
    if (action_type === 'update') {
      const assignments = fields.map(({column, value}) => Prisma.sql`${column} = ${value}`);
      await tx.$executeRaw`UPDATE ${table} SET ${Prisma.join(assignments)} WHERE species_id = ${species_id}`;
    } else {
      await tx.$executeRaw`INSERT INTO ${table} (species_id, ${Prisma.join(fields.map(f => f.column))})
        VALUES (${species_id}, ${Prisma.join(fields.map(f => f.value))})`;
    }
  }
}
