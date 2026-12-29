import { ConflictException, Injectable, NotFoundException } from '@nestjs/common';
import { randomUUID } from 'node:crypto';
import { PrismaService } from '../prisma/prisma.service';
import { AssistantBotService } from './assistantbot.service';
import type { AssistantBotAnswer, AssistantBotScope } from './assistantbot.service';

interface ChatTurn {
  question: string;
  result: AssistantBotAnswer;
}

export interface ChatSession {
  session_id: string;
  turn_count: number;
  turns: ChatTurn[];
}

@Injectable()
export class AssistantChatService {
  constructor(
    private readonly db: PrismaService,
    private readonly assistant: AssistantBotService,
  ) {}

  async read(userId: string, sessionId: string | null = null): Promise<ChatSession | null> {
    const [session] = await this.db.$queryRaw<ChatSession[]>`
      SELECT s.session_id, s.turn_count, COALESCE(history.turns, '[]'::jsonb) AS turns
      FROM (
        SELECT session_id, turn_count FROM assistant_chat_sessions
        WHERE user_id = ${userId}::uuid AND (${sessionId}::uuid IS NULL OR session_id = ${sessionId}::uuid)
        ORDER BY updated_at DESC, session_id LIMIT 1
      ) s
      CROSS JOIN LATERAL (
        SELECT jsonb_agg(jsonb_build_object('question', t.question, 'result', t.result) ORDER BY t.position) AS turns
        FROM (
          SELECT position, question, result FROM assistant_chat_turns
          WHERE session_id = s.session_id ORDER BY position DESC LIMIT 30
        ) t
      ) history
    `;
    if (sessionId && !session) throw new NotFoundException('Không tìm thấy cuộc trò chuyện.');
    return session ?? null;
  }

  async answer(userId: string, sessionId: string | null, question: string, scope: AssistantBotScope) {
    const previous = sessionId ? await this.read(userId, sessionId) : null;
    const turns = previous?.turns ?? [];
    const context = turns.at(-1)?.result.context;
    const result = await this.assistant.answer(question, turns.slice(-6).map(turn => turn.question), scope, context);
    const id = sessionId ?? randomUUID();
    const count = previous?.turn_count ?? 0;
    await this.db.$transaction(async (tx) => {
      if (!previous) {
        await tx.$executeRaw`
          INSERT INTO assistant_chat_sessions (session_id, user_id)
          VALUES (${id}::uuid, ${userId}::uuid)
        `;
      }
      const updated = await tx.$executeRaw`
        UPDATE assistant_chat_sessions SET turn_count = turn_count + 1, updated_at = now()
        WHERE session_id = ${id}::uuid AND user_id = ${userId}::uuid AND turn_count = ${count}
      `;
      if (!updated) throw new ConflictException('Cuộc trò chuyện đã có lượt mới. Hãy tải lại rồi thử lại.');
      await tx.$executeRaw`
        INSERT INTO assistant_chat_turns (session_id, position, question, result)
        VALUES (${id}::uuid, ${count + 1}, ${question.trim()}, ${JSON.stringify(result)}::jsonb)
      `;
    });
    return { ...result, session_id: id };
  }
}
