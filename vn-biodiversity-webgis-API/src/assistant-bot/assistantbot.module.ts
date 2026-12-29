import { Module } from '@nestjs/common';
import { AssistantBotService } from './assistantbot.service';

import { AuthModule } from '../auth/auth.module';
import { AssistantBotController } from './assistantbot.controller';
import { AssistantChatService } from './assistant-chat.service';
import { STAC_ENV, STAC_FETCH } from './assistantbot.runtime';

@Module({
  imports: [AuthModule], controllers: [AssistantBotController],
  providers: [
    { provide: STAC_ENV, useFactory: () => (name: string) => process.env[name] },
    { provide: STAC_FETCH, useFactory: () => globalThis.fetch.bind(globalThis) },
    AssistantBotService, AssistantChatService,
  ],
  exports: [AssistantBotService],
})
export class AssistantBotModule {}
