import sys
from pathlib import Path

path_to_utils = Path(__file__).parent.parent
sys.path.insert(0, str(path_to_utils))

from confluent_kafka import Producer
from dotenv import load_dotenv
from logs.logger import setup_logger

from producer_utils import retrieve_real_time_data, get_stock_details
from script.utils import load_environment_variables
import os
load_dotenv()


# Host runs point at Redpanda's external listener (localhost:9094); in-cluster
# runs set KAFKA_BOOTSTRAP=redpanda:9092. Topic + schema are unchanged.
kafka_bootstrap_servers = os.environ.get("KAFKA_BOOTSTRAP", "localhost:9094")
kafka_config = {
    "bootstrap.servers": kafka_bootstrap_servers,
}
producer = Producer(kafka_config)

if __name__ == '__main__':
    logger = setup_logger(__name__, 'producer.log')
    env_vars = load_environment_variables()
    retrieve_real_time_data(producer,
                            env_vars.get("STOCKS"),
                            env_vars.get("STOCK_PRICE_KAFKA_TOPIC"),
                            logger
                            )


