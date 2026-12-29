import {
  CallHandler,
  ExecutionContext,
  Injectable,
  NestInterceptor,
} from '@nestjs/common';
import { mergeMap, of, timer } from 'rxjs';

@Injectable()
export class EmailPrivacyInterceptor implements NestInterceptor {
  intercept(_context: ExecutionContext, next: CallHandler) {
    const start = Date.now();
    return next.handle().pipe(
      mergeMap((value) => {
        const remaining = 400 - (Date.now() - start);
        return remaining > 0
          ? timer(remaining).pipe(mergeMap(() => of(value)))
          : of(value);
      }),
    );
  }
}
