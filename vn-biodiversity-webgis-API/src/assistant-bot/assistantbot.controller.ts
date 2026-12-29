import { BadRequestException, Body, Controller, Get, Post, Req, UseGuards } from '@nestjs/common';
import type { Request } from 'express';
import { JwtAuthGuard } from '../auth/guards/jwt-auth.guard';
import type { AuthTokenPayload } from '../auth/types/auth-user.type';
import { AssistantChatService } from './assistant-chat.service';
import { AssistantBotService } from './assistantbot.service';
import type { AssistantBotAnswer, AssistantBotScope } from './assistantbot.service';

type AssistantRequest = Request & { user: AuthTokenPayload };

@Controller('assistant-bot')
@UseGuards(JwtAuthGuard)
export class AssistantBotController {
  constructor(private readonly service: AssistantBotService, private readonly chats: AssistantChatService) {}
  @Get('health')
  health() {
    return this.service.health();
  }
  @Get('chat/latest')
  latest(@Req() request: AssistantRequest) {
    return this.chats.read(request.user.sub);
  }

  @Post('answer')
  answer(@Req() request: AssistantRequest,
         @Body() body: ({ question?: string; history?: string[]; session_id?: string | null } & AssistantBotScope) | undefined): Promise<AssistantBotAnswer> {
    const scope = {
      entity_id: body?.entity_id, region_key: body?.region_key, start: body?.start, end: body?.end, decoding: body?.decoding,
      map_selection: body?.map_selection, clear_map: body?.clear_map,
    };
    const session = body?.session_id;
    if (session === undefined) return this.service.answer(body?.question ?? '', body?.history ?? [], scope);
    if (session !== null && (typeof session !== 'string' ||
        !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(session))) {
      throw new BadRequestException('Mã cuộc trò chuyện không hợp lệ.');
    }
    return this.chats.answer(request.user.sub, session, body?.question ?? '', scope);
  }
}
