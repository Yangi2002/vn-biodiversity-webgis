import { HttpParams } from '@angular/common/http';
import type { EditorChangeRequest } from '../../models/editor.model';

export interface ReviewRequest extends EditorChangeRequest {
  submitter: string;
  reviewer: string | null;
  reviewed_at: string | null;
}
import { Injectable, inject } from '@angular/core';
import { API_ENDPOINTS } from '../../../core/api/api-endpoints';
import { HttpApiService } from '../../../core/api/http-api.service';
import type { GovernancePermission, GovernanceRole, RolePermissionMatrix } from '../../models/auth/auth.model';

@Injectable({
  providedIn: 'root',
})
export class DataGovernanceService {
  private readonly api = inject(HttpApiService);

  requests(status: string, sourceTable: string, page: number) {
    const params = new HttpParams().set('status', status).set('sourceTable', sourceTable).set('page', page);
    return this.api.get<{ items: ReviewRequest[]; hasNext: boolean }>('/data-governance/requests', params);
  }

  review(ids: string[], decision: 'approved' | 'rejected', note: string) {
    return this.api.post<{ count: number }>('/data-governance/requests/review', { ids, decision, note });
  }

  roleMatrix() {
    return this.api.get<RolePermissionMatrix>(API_ENDPOINTS.authPermissionMatrix);
  }

  updateRolePermissions(roleCode: GovernanceRole, permissions: GovernancePermission[]) {
    return this.api.patch<RolePermissionMatrix>(API_ENDPOINTS.authRolePermissions(roleCode), { permissions });
  }
}
