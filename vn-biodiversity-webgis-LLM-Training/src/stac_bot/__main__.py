"""Entry point for explicit offline/read-only rebuild operations."""
import argparse
import json


def main():
    import sys
    if callable(getattr(sys.stdout, 'reconfigure', None)):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['inventory','species','evidence','occurrences','regions','lookup','retrieve','rag-query','environment','benchmark','dataset','dataset-check','label-candidates','qa-audit','tokenizer','pretrain','sft-check','sft','evaluate','compare'])
    parser.add_argument('--env-file', help='Local .env file; only database settings are read')
    parser.add_argument('--name', help='Exact Vietnamese or scientific species name')
    parser.add_argument('--table', help='Scientific species table')
    parser.add_argument('--species-id', help='Database species ID')
    parser.add_argument('--source', help='Official API source key')
    parser.add_argument('--api-name', help='Explicit provider lookup name')
    parser.add_argument('--question', help='Question or keyword query')
    parser.add_argument('--region', help='GEE region key in PostgreSQL')
    parser.add_argument('--start', help='Start date inclusive, YYYY-MM-DD')
    parser.add_argument('--end', help='End date exclusive, YYYY-MM-DD')
    parser.add_argument('--output', help='Output directory or tokenizer file')
    parser.add_argument('--dataset', help='Prepared corpus directory')
    parser.add_argument('--tokenizer', help='Tokenizer JSON path')
    parser.add_argument('--train-file', help='Human-reviewed SFT train JSONL')
    parser.add_argument('--validation-file', help='Human-reviewed SFT validation JSONL')
    parser.add_argument('--checkpoint', help='Native checkpoint path')
    parser.add_argument('--continue-from', help='Pretraining checkpoint used to continue with optimizer state')
    parser.add_argument('--baseline', help='Native baseline checkpoint path for comparison')
    parser.add_argument('--embedding-path', help='Local embedding model directory')
    parser.add_argument('--index-model', help='Exact embedding_model value in PostgreSQL')
    parser.add_argument('--reranker-path', help='Local reranker model directory')
    parser.add_argument('--steps', type=int, default=1000)
    parser.add_argument('--batch-size', type=int, default=4)
    parser.add_argument('--eval-every', type=int, default=100)
    parser.add_argument('--device', choices=['cuda','cpu'], default='cuda')
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--execute', action='store_true', help='Explicitly run data generation or training')
    args = parser.parse_args()
    from .data import inventory, load_db_env
    if args.env_file:
        load_db_env(args.env_file)
    if args.command == 'inventory':
        print(json.dumps(inventory(), ensure_ascii=False, indent=2))
    elif args.command == 'species':
        from .retrieval import search_species
        print(json.dumps(search_species(args.name), ensure_ascii=False, indent=2))
    elif args.command == 'evidence':
        from .retrieval import species_evidence
        print(json.dumps(species_evidence(args.table,args.species_id), ensure_ascii=False, indent=2))
    elif args.command == 'occurrences':
        from .retrieval import species_occurrences
        print(json.dumps(species_occurrences(args.table,args.species_id),ensure_ascii=False,indent=2,default=str))
    elif args.command == 'regions':
        from .retrieval import species_regions
        print(json.dumps(species_regions(args.table,args.species_id),ensure_ascii=False,indent=2,default=str))
    elif args.command == 'lookup':
        from .sources import lookup
        print(json.dumps(lookup(args.source,args.name),ensure_ascii=False,indent=2))
    elif args.command == 'retrieve':
        from .rag import search,LocalModels
        if args.embedding_path:
            result=LocalModels(args.embedding_path,args.index_model,args.reranker_path).search(args.question)
        else:
            if args.index_model or args.reranker_path:parser.error('--index-model and --reranker-path require --embedding-path')
            result=search(args.question)
        print(json.dumps(result,ensure_ascii=False,indent=2,default=str))
    elif args.command == 'rag-query':
        from .evidence import evidence_bundle
        print(json.dumps(evidence_bundle(args.question,region_key=args.region,start=args.start,end=args.end,source_table=args.table,species_id=args.species_id,api_source=args.source,api_name=args.api_name),ensure_ascii=False,indent=2,default=str))
    elif args.command == 'environment':
        from .rag import environment
        print(json.dumps(environment(args.region,args.start,args.end),ensure_ascii=False,indent=2,default=str))
    elif args.command == 'benchmark':
        if not args.validation_file:parser.error('--validation-file is required')
        from .benchmark import evaluate_retrieval
        from .rag import search
        print(json.dumps(evaluate_retrieval(args.validation_file,search),ensure_ascii=False,indent=2))
    elif args.command == 'dataset-check':
        if not args.dataset:parser.error('--dataset is required')
        from .train import verify_dataset
        print(json.dumps(verify_dataset(args.dataset),ensure_ascii=False,indent=2))
    elif args.command == 'qa-audit':
        if not args.dataset:parser.error('--dataset is required')
        from .qa_audit import audit_directory
        print(json.dumps(audit_directory(args.dataset),ensure_ascii=False,indent=2))
    elif args.command == 'sft-check':
        if not args.train_file or not args.validation_file:parser.error('--train-file and --validation-file are required')
        from .train import reviewed_sft_splits
        train,validation=reviewed_sft_splits(args.train_file,args.validation_file)
        print(json.dumps({'train':len(train),'validation':len(validation),'entity_overlap':False,'exact_evidence_overlap':False,'model_executed':False},indent=2))
    elif args.command in {'dataset','label-candidates','tokenizer','pretrain','sft','evaluate','compare'}:
        if not args.execute:
            parser.error('This action requires --execute')
        if args.command not in {'evaluate','compare'} and not args.output:parser.error('--output is required')
        if args.command == 'dataset':
            from .dataset import build
            result=build(args.output)
        elif args.command == 'label-candidates':
            from .labels import build_candidates
            result=build_candidates(args.output)
        elif args.command == 'tokenizer':
            if not args.dataset:parser.error('--dataset is required')
            from .train import tokenizer_build
            result=tokenizer_build(args.dataset,args.output)
        elif args.command == 'pretrain':
            if not args.dataset or not args.tokenizer:parser.error('--dataset and --tokenizer are required')
            from .train import pretrain
            result=pretrain(args.dataset,args.tokenizer,args.output,steps=args.steps,batch_size=args.batch_size,device=args.device,resume=args.resume,eval_every=args.eval_every,continue_from=args.continue_from)
        elif args.command == 'sft':
            if not all((args.train_file,args.validation_file,args.tokenizer,args.checkpoint)):
                parser.error('SFT requires --train-file, --validation-file, --tokenizer and --checkpoint')
            from .train import fine_tune
            result=fine_tune(args.train_file,args.validation_file,args.tokenizer,args.checkpoint,args.output,steps=args.steps,batch_size=args.batch_size,device=args.device,resume=args.resume,eval_every=args.eval_every)
        elif args.command == 'evaluate':
            if not all((args.validation_file,args.tokenizer,args.checkpoint)):
                parser.error('Evaluation requires --validation-file, --tokenizer and --checkpoint')
            from .evaluate import evaluate
            result=evaluate(args.validation_file,args.tokenizer,args.checkpoint,device=args.device)
        else:
            if not all((args.validation_file,args.tokenizer,args.checkpoint,args.baseline)):
                parser.error('Comparison requires --validation-file, --tokenizer, --baseline and --checkpoint')
            from .evaluate import evaluate,compare_results
            before=evaluate(args.validation_file,args.tokenizer,args.baseline,device=args.device)
            after=evaluate(args.validation_file,args.tokenizer,args.checkpoint,device=args.device)
            result={'comparison':compare_results(before,after),'baseline':before,'candidate':after}
        print(json.dumps(result,ensure_ascii=False,indent=2,default=str))


if __name__ == '__main__':
    main()
