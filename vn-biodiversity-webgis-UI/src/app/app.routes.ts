import { Routes } from '@angular/router';
import { EmailAccountPage } from './pages/email-account/email-account.page';
import { HomePage } from './pages/home/home.page';
import { MapPage } from './pages/map/map.page';
import { NationalParkDetailPage } from './pages/map/national-park/national-park-detail.page';
import { SpeciesDetailPage } from './pages/species-detail/species-detail.page';
import { SpeciesListPage } from './pages/species-list/species-list.page';
import { StatisticsPage } from './pages/statistics/statistics.page';
import { TaxonomyPage } from './pages/taxonomy/taxonomy.page';
import { EndangeredSpeciesPage } from './pages/endangered-species/endangered-species.page';
import { adminAuthGuard } from './core/auth/admin-auth.guard';
import { adminPermissionGuard } from './core/auth/admin-permission.guard';
import { LoginPage } from './pages/login/login.page';
import { NatureReservesPage } from './pages/nature-reserves/nature-reserves.page';
import { NatureReserveDetailPage } from './pages/nature-reserve-detail/nature-reserve-detail.page';
import { RegisterPage } from './pages/register/register.page';
import { AccountPage } from './pages/account/account.page';
import { AssistantBotPage } from './pages/assistantbot/assistantbot.page';

export const routes: Routes = [
  { path: 'verify-email', component: EmailAccountPage, data: { mode: 'verify-email' }, title: 'Xác thực email' },
  { path: 'verify-email', component: EmailAccountPage, data: { mode: 'verify-email' }, title: 'Xác thực email' },
  { path: 'reset-password', component: EmailAccountPage, data: { mode: 'reset-password' }, title: 'Đặt lại mật khẩu' },
  { path: 'forgot-password', component: EmailAccountPage, data: { mode: 'forgot-password' }, title: 'Quên mật khẩu' },
  {
    path: 'assistantbot',
    component: AssistantBotPage,
    title: 'Chế độ AI | STACBOT-1.0',
  },
  {
    path: 'ai',
    redirectTo: 'assistantbot',
    pathMatch: 'full',
  },
  {
    path: '',
    component: HomePage,
    title: 'VN Biodiversity WebGIS',
  },
  {
    path: 'search',
    redirectTo: 'species-list',
    pathMatch: 'full',
  },
  {
    path: 'species',
    redirectTo: 'species-list',
    pathMatch: 'full',
  },
  {
    path: 'species-list',
    component: SpeciesListPage,
    title: 'Danh mục loài',
  },
  {
    path: 'species/:sourceTable/:speciesId',
    component: SpeciesDetailPage,
    title: 'Chi tiết loài',
  },
  {
    path: 'taxonomy',
    component: TaxonomyPage,
    title: 'Phân loại sinh học',
  },
  {
    path: 'map',
    component: MapPage,
    title: 'Bản đồ WebGIS',
  },
  {
    path: 'map/national-park/:parkId',
    component: NationalParkDetailPage,
    title: 'Chi tiết vườn quốc gia',
  },
  {
    path: 'statistics',
    component: StatisticsPage,
    title: 'Thống kê biodiversity',
  },
  {
    path: 'endangered-species',
    component: EndangeredSpeciesPage,
    title: 'Danh sách đỏ',
  },
  {
    path: 'nature-reserves',
    component: NatureReservesPage,
    title: 'Khu bảo tồn thiên nhiên',
  },
  {
    path: 'nature-reserves/:sourceId',
    component: NatureReserveDetailPage,
    title: 'Hồ sơ khu bảo tồn',
  },
   {
    path: 'login',
    component: LoginPage,
    title: 'Đăng nhập',
   },
  {
    path: 'register',
    component: RegisterPage,
    title: 'Đăng ký tài khoản',
  },
  {
    path: 'account',
    component: AccountPage,
    canActivate: [adminAuthGuard],
    title: 'Tài khoản của tôi',
  },
  {
    path: 'admin',
    canActivate: [adminAuthGuard, adminPermissionGuard],
    data: {
      roles: ['administrator'],
    },
    loadChildren: () => import('./pages/admin/admin.routes').then(m => m.adminRoutes),
    title: 'Admin',
  },
  {
    path: 'editor',
    canActivate: [adminAuthGuard, adminPermissionGuard],
    data: {
      roles: ['editor-staff'],
      permissions: ['species.view.full'],
    },
    loadChildren: () => import('./pages/editor/editor.routes').then(m => m.editorRoutes),
    title: 'Biên tập dữ liệu',
  },
];
