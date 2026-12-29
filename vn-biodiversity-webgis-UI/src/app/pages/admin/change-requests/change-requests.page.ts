import { DatePipe, KeyValuePipe } from '@angular/common';
import { Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { finalize } from 'rxjs';
import { DataGovernanceService, type ReviewRequest } from '../../../data-access/services/governance/data-governance.service';
import { ManagementSidebarComponent } from '../../../shared/components/management-sidebar/management-sidebar.component';

@Component({
  selector: 'app-change-requests-page',
  imports: [ManagementSidebarComponent, FormsModule, DatePipe, KeyValuePipe, RouterLink],
  templateUrl: './change-requests.page.html',
  styleUrl: './change-requests.page.css',
})
export class ChangeRequestsPage {
  private readonly service = inject(DataGovernanceService);
  readonly items = signal<ReviewRequest[]>([]);
  readonly selected = signal<string[]>([]);
  readonly busy = signal(false);
  readonly error = signal('');
  readonly message = signal('');
  readonly labels: Record<string, string> = {
    scientificName: 'Tên khoa học', vietnameseName: 'Tên Việt', className: 'Lớp', order: 'Bộ', family: 'Họ',
    identification: 'Nhận dạng', ecology: 'Sinh thái', distribution: 'Phân bố', conservationStatus: 'Bảo tồn',
    protectionMeasures: 'Biện pháp bảo vệ', description: 'Mô tả', references: 'Tài liệu dẫn',
  };
  readonly sources = {
    animal_db_vn: 'Động vật', plant_db_vn: 'Thực vật', insect_db_vn: 'Côn trùng',
    fungi_db_vn: 'Nấm', algae_db_vn: 'Tảo', protista_db_vn: 'Nguyên sinh',
  };
  status = 'pending';
  sourceTable = '';
  page = 1;
  hasNext = false;
  note = '';

  constructor() {
    this.load();
  }

  load(page = 1) {
    this.page = page;
    this.selected.set([]);
    this.items.set([]);
    this.hasNext = false;
    this.busy.set(true);
    this.error.set('');
    this.service.requests(this.status, this.sourceTable, page).pipe(
      finalize(() => this.busy.set(false)),
    ).subscribe({
      next: result => {
        this.items.set(result.items);
        this.hasNext = result.hasNext;
      },
      error: () => this.error.set('Không tải được danh sách yêu cầu.'),
    });
  }

  allIds() {
    return this.items().map(item => item.request_id);
  }

  toggle(id: string, checked: boolean) {
    this.selected.update(ids => checked ? [...ids, id] : ids.filter(value => value !== id));
  }

  review(decision: 'approved' | 'rejected') {
    if (this.busy() || !this.selected().length) return;
    this.busy.set(true);
    this.message.set('');
    this.error.set('');
    this.service.review(this.selected(), decision, this.note).subscribe({
      next: result => {
        this.note = '';
        this.message.set(decision === 'approved' ? `Đã công bố ${result.count} hồ sơ.` : `Đã từ chối ${result.count} yêu cầu.`);
        this.load();
      },
      error: error => {
        this.busy.set(false);
        this.error.set(error.error?.message || 'Không xử lý được nhóm yêu cầu.');
      },
    });
  }
}
