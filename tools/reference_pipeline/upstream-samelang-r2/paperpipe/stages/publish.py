from ..common import repo_key, record_stage
from ..prebuilt_delivery import convert

def run(repo):
    result=convert(repo_key(repo),'swe-sweep')
    record_stage(repo,'publish',{'status':'published','delivery_profile':result['schema'],'task_dir':result['task_dir'],'n_subtasks':result['n_subtasks']})
    return result
