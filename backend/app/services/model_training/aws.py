"""AWS calls for an admin-configured shared SageMaker base endpoint."""

import json
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

TRAIN_INSTANCE = "ml.g5.xlarge"


def session(provider):
    if not provider.is_enabled or not provider.api_key or not provider.api_secret:
        raise ValueError("Configure active SageMaker credentials on the Models page")
    key, secret = provider.decrypt_credentials()
    if not key or not secret:
        raise ValueError("SageMaker credentials are missing")
    return boto3.Session(
        aws_access_key_id=key,
        aws_secret_access_key=secret["secret"] if isinstance(secret, dict) else secret,
        aws_session_token=secret["token"] if isinstance(secret, dict) else None,
        region_name=provider.additional_config["region"],
    )


def job_name(run):
    return "bow-" + run.id


def submit(provider, run):
    config = provider.additional_config
    region, bucket = config["region"], config["bucket"]
    aws = session(provider)
    sm = aws.client("sagemaker")
    name = job_name(run)
    try:
        existing = sm.describe_training_job(TrainingJobName=name)
        return existing["TrainingJobStatus"]
    except ClientError as error:
        if error.response["Error"]["Code"] != "ValidationException":
            raise
    prefix = f"bow-training/{run.organization_id}/{run.id}/"
    s3 = aws.client("s3")
    for key, data in [
        ("trainer.py", Path(__file__).with_name("trainer.py").read_bytes()),
        ("recipe.json", json.dumps(run.recipe).encode()),
        ("examples.json", json.dumps(run.dataset).encode()),
    ]:
        s3.put_object(Bucket=bucket, Key=prefix + "input/" + key, Body=data, ServerSideEncryption="AES256")
    image = f"763104351884.dkr.ecr.{region}.amazonaws.com/huggingface-pytorch-training:2.5.1-transformers4.49.0-gpu-py311-cu124-ubuntu22.04"
    try:
        sm.create_training_job(
            TrainingJobName=name,
            RoleArn=config["role_arn"],
            AlgorithmSpecification={
                "TrainingImage": image,
                "TrainingInputMode": "File",
                "ContainerEntrypoint": ["/bin/bash", "-ec"],
                "ContainerArguments": [
                    "python -m pip install --quiet peft==0.14.0 && python -u /opt/ml/input/data/input/trainer.py"
                ],
            },
            InputDataConfig=[
                {
                    "ChannelName": "input",
                    "DataSource": {
                        "S3DataSource": {
                            "S3DataType": "S3Prefix",
                            "S3Uri": f"s3://{bucket}/{prefix}input/",
                            "S3DataDistributionType": "FullyReplicated",
                        }
                    },
                }
            ],
            OutputDataConfig={"S3OutputPath": f"s3://{bucket}/{prefix}output/"},
            ResourceConfig={"InstanceCount": 1, "InstanceType": TRAIN_INSTANCE, "VolumeSizeInGB": 40},
            StoppingCondition={"MaxRuntimeInSeconds": run.recipe["max_seconds"]},
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ResourceInUse":
            raise
    return "InProgress"


def progress(provider, run):
    aws = session(provider)
    result = aws.client("sagemaker").describe_training_job(TrainingJobName=job_name(run))
    points = {}
    evaluation = None
    try:
        pages = (
            aws.client("logs")
            .get_paginator("filter_log_events")
            .paginate(
                logGroupName="/aws/sagemaker/TrainingJobs",
                logStreamNamePrefix=job_name(run) + "/",
                filterPattern="?BOW_METRIC ?BOW_EVAL",
            )
        )
        for page in pages:
            for event in page["events"]:
                if "BOW_EVAL " in event["message"]:
                    evaluation = json.loads(event["message"].split("BOW_EVAL ", 1)[1])
                    continue
                point = json.loads(event["message"].split("BOW_METRIC ", 1)[1])
                points[point["step"]] = point
    except ClientError as error:
        if error.response["Error"]["Code"] not in {"ResourceNotFoundException", "AccessDeniedException"}:
            raise
    return result, [points[s] for s in sorted(points)], evaluation


def hosting_rate(provider):
    """Price the allocated fleet, including a capacity-pool fallback when one was used."""
    aws = session(provider)
    cfg = provider.additional_config
    endpoint = aws.client("sagemaker").describe_endpoint(EndpointName=cfg["endpoint"])
    if endpoint["EndpointStatus"] != "InService":
        return None
    sm = aws.client("sagemaker")
    variants = sm.describe_endpoint_config(EndpointConfigName=endpoint["EndpointConfigName"])["ProductionVariants"]
    single_types = {v["VariantName"]: v.get("InstanceType") for v in variants}
    pricing = aws.client("pricing", region_name="us-east-1")
    hourly = 0
    for variant in endpoint["ProductionVariants"]:
        pools = variant.get("InstancePools") or [
            {
                "InstanceType": single_types[variant["VariantName"]],
                "CurrentInstanceCount": variant.get("CurrentInstanceCount", 0),
            }
        ]
        for pool in pools:
            count = pool.get("CurrentInstanceCount", 0)
            if not count:
                continue
            products = pricing.get_products(
                ServiceCode="AmazonSageMaker",
                Filters=[
                    {"Type": "TERM_MATCH", "Field": "regionCode", "Value": cfg["region"]},
                    {"Type": "TERM_MATCH", "Field": "instanceType", "Value": pool["InstanceType"] + "-Hosting"},
                ],
            )["PriceList"]
            if len(products) != 1:
                return None
            prices = [
                float(d["pricePerUnit"]["USD"])
                for offer in json.loads(products[0])["terms"]["OnDemand"].values()
                for d in offer["priceDimensions"].values()
                if d["unit"] in {"Hrs", "Hours"}
            ]
            if len(prices) != 1:
                return None
            hourly += count * prices[0]
    return hourly or None


def serving_context_window(provider):
    """Read the shared LMI model's serving limit independently of SFT sample length."""
    sm = session(provider).client("sagemaker")
    base = sm.describe_inference_component(InferenceComponentName=provider.additional_config["base_component"])
    model_name = base["Specification"].get("ModelName")
    if not model_name:
        return None
    container = sm.describe_model(ModelName=model_name).get("PrimaryContainer") or {}
    raw = (container.get("Environment") or {}).get("OPTION_MAX_MODEL_LEN")
    return int(raw) if str(raw).isdigit() and int(raw) > 0 else None


def attach(provider, run, artifact):
    sm = session(provider).client("sagemaker")
    cfg = provider.additional_config
    name = job_name(run)
    try:
        result = sm.describe_inference_component(InferenceComponentName=name)
        if result["EndpointName"] != cfg["endpoint"]:
            raise ValueError("Adapter belongs to a different endpoint")
        return result["InferenceComponentStatus"]
    except ClientError as error:
        if error.response["Error"]["Code"] != "ValidationException":
            raise
    try:
        sm.create_inference_component(
            InferenceComponentName=name,
            EndpointName=cfg["endpoint"],
            Specification={"BaseInferenceComponentName": cfg["base_component"], "Container": {"ArtifactUrl": artifact}},
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ResourceInUse":
            raise
    return "Creating"


def detach(provider, run):
    sm = session(provider).client("sagemaker")
    name = job_name(run)
    try:
        component = sm.describe_inference_component(InferenceComponentName=name)
    except ClientError as error:
        if error.response["Error"]["Code"] == "ValidationException" and any(
            part in error.response["Error"]["Message"].lower()
            for part in ("does not exist", "could not find", "not found")
        ):
            return True
        raise
    if component["EndpointName"] != provider.additional_config["endpoint"]:
        raise ValueError("Adapter belongs to a different endpoint")
    if component["InferenceComponentStatus"] != "Deleting":
        sm.delete_inference_component(InferenceComponentName=name)
    return False


def stop(provider, run):
    sm = session(provider).client("sagemaker")
    sm.stop_training_job(TrainingJobName=job_name(run))
